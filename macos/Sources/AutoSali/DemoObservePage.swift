#if os(macOS)
  import AppKit
  import AutoSaliCore
  import Charts
  import Combine
  import SwiftUI
  import UniformTypeIdentifiers

  private enum DemoTime {
    static func stamp(_ ms: Int) -> String { ShanghaiClock.event(ms) }

    static func age(_ ms: Int, at: Int) -> String {
      guard at >= ms else { return "时钟待核实" }
      let seconds = (at - ms) / 1000
      if seconds < 60 { return "\(seconds) 秒" }
      if seconds < 3600 { return "\(seconds / 60) 分 \(seconds % 60) 秒" }
      return "\(seconds / 3600) 小时 \((seconds / 60) % 60) 分"
    }
  }

  @MainActor private enum DemoExportPanel {
    static func destination(start: Int) -> URL? {
      let panel = NSSavePanel()
      panel.title = "导出会话记录"
      panel.message = "从北京 " + DemoTime.stamp(start) + " 起至首次读取，导出完整会话，忽略当前筛选。含委托、成交、到期标签与虚拟金额，排除账户身份与凭据。仅供本机复盘。请选择本地非同步目录。"
      panel.nameFieldStringValue = "AutoSali-会话-北京-\(ShanghaiClock.filename(start)).jsonl"
      if let type = UTType(filenameExtension: "jsonl") { panel.allowedContentTypes = [type] }
      return panel.runModal() == .OK ? panel.url : nil
    }

    static func save(
      session: DemoObservation.Session, to file: URL,
      load: @Sendable (DemoObserveQuery) async throws -> DemoObservation
    ) async -> String {
      guard file.lastPathComponent.lowercased() != "redacted-simulation.jsonl" else {
        return "此文件名已保留，请换一个名称。"
      }
      do {
        let result = try await DemoResearch.save(session: session, to: file, load: load)
        return "已保存 \(result.count) 条记录，含 \(result.fills) 笔成交和 \(result.labels) 条到期标签。截至 \(DemoSessionStatus.eventTime(result.cutoff))。文件末行附清单和摘要。"
      } catch {
        return DemoResearch.failureMessage(error)
      }
    }
  }

  @MainActor struct DemoRunExport: View {
    let status: DemoSessionStatus?
    let load: @Sendable (DemoObserveQuery) async throws -> DemoObservation
    private final class Progress: ObservableObject {
      @Published var exporting = false
      @Published var notice: String?
    }
    @StateObject private var progress = Progress()

    var body: some View {
      VStack(alignment: .leading, spacing: 4) {
        Button {
          guard !progress.exporting, let id = status?.runExportID, let start = status?.startedAt,
            let file = DemoExportPanel.destination(start: start)
          else { return }
          progress.exporting = true
          progress.notice = "正在核对本次运行数据…"
          Task {
            defer { progress.exporting = false }
            do {
              let data = try await load(DemoObserveQuery(sessionId: id))
              guard let session = data.session, session.id == id, session.source == .official
              else { throw ClientError.mismatch }
              progress.notice = await DemoExportPanel.save(session: session, to: file, load: load)
            } catch {
              progress.notice = DemoResearch.failureMessage(error)
            }
          }
        } label: {
          Label("导出本场记录", systemImage: "square.and.arrow.down")
        }
        .accessibilityIdentifier("demo.export")
        .disabled(progress.exporting || status?.runExportID == nil)
        if let notice = progress.notice {
          Text(notice).font(.callout).fixedSize(horizontal: false, vertical: true)
        } else {
          Text(status?.runExportID == nil ? "启动会话后可导出本机记录。" : "北京时间 · 本次会话 · JSONL")
            .font(.caption).foregroundStyle(.secondary)
        }
      }
    }
  }

  /// 本页只依赖一个读函数。切换会话、筛选或翻页时，过期请求不能覆盖新选择。
  @MainActor struct RecordBrowser: View {
    final class Filters: ObservableObject { @Published var all = false }
    @StateObject private var filters = Filters()
    @EnvironmentObject private var model: ConsoleModel
    @ObservedObject var desk: ReleaseDesk
    let focus: DemoObservePage.Focus
    let link: ConsoleModel.DecisionLink?

    var body: some View {
      let current = desk.version(for: model.demoStatus)
      let scope = filters.all || link != nil ? nil : current
      VStack(alignment: .leading, spacing: 12) {
        if let current, link == nil {
          Picker("查看范围", selection: $filters.all) {
            Text("ProvMO " + current).tag(false)
            Text("全部会话").tag(true)
          }.pickerStyle(.segmented).frame(maxWidth: 350)
        }
        DemoObservePage(focus: focus, link: link) { query in
          try await Client().demoObserve(query.forModel(scope))
        }.id(scope ?? "archive")
      }
    }
  }

  @MainActor struct DemoObservePage: View {
    enum Focus: String {
      case review = "模拟盘观察"
      case executions = "委托与成交"
      case funds = "资金复盘"
    }
    private let focus: Focus
    private struct RequestKey: Hashable {
      let query: DemoObserveQuery
      let revision: Int
    }

    private final class Replay: ObservableObject {
      @Published var data: DemoObservation?
      @Published var failed = false
      @Published var problem = ""
      @Published var linkedSymbol: String?
      @Published var selected = ""
      @Published var kind: DemoObservation.Kind?
      @Published var cursors: [Int] = []
      @Published var search = ""
      @Published var trace: String?
      @Published var exporting = false
      @Published var exportNotice: String?
      @Published var loaded: DemoObserveQuery?
      @Published var revision = 0
      @Published var section = 0
      let focus: Focus

      init(focus: Focus, link: ConsoleModel.DecisionLink?) {
        self.focus = focus
        switch focus {
        case .review: break
        case .executions:
          section = 1
          kind = .order
          selected = link?.session ?? ""
          trace = link?.decision
          linkedSymbol = link?.symbol
        case .funds: section = 2
        }
      }

      var request: RequestKey {
        RequestKey(
          query: DemoObserveQuery(
            sessionId: selected.isEmpty ? nil : selected, kind: section == 0 || trace != nil ? nil : kind, before: cursors.last,
            decisionId: trace, timeline: section == 0),
          revision: revision)
      }

      func select(_ id: String) {
        selected = id
        if focus != .executions { kind = nil }
        search = ""
        trace = nil
        linkedSymbol = nil
        exportNotice = nil
        cursors = []
      }
    }

    @StateObject private var replay: Replay
    let load: @Sendable (DemoObserveQuery) async throws -> DemoObservation

    init(focus: Focus = .review, link: ConsoleModel.DecisionLink? = nil, load: @escaping @Sendable (DemoObserveQuery) async throws -> DemoObservation) {
      self.focus = focus
      _replay = StateObject(wrappedValue: Replay(focus: focus, link: link))
      self.load = load
    }

    private func export(_ session: DemoObservation.Session) {
      guard !replay.exporting, let file = DemoExportPanel.destination(start: session.startedAt)
      else { return }
      replay.exporting = true
      replay.exportNotice = "正在核对并导出整个会话，筛选条件不影响导出范围。"
      Task {
        defer { replay.exporting = false }
        let message = await DemoExportPanel.save(session: session, to: file, load: load)
        replay.exportNotice = "北京 " + DemoTime.stamp(session.startedAt) + " 启动的场次 · " + message
      }
    }

    private func refresh(_ request: RequestKey) async {
      replay.failed = false
      #if AUTOSALI_MAC_CHECK
        // 独立外观验收不能接触用户的管理套接字。
        replay.failed = true
      #else
        repeat {
          do {
            let data = try await load(request.query)
            guard !Task.isCancelled, replay.request == request else { return }
            replay.loaded = request.query
            replay.data = data
            replay.failed = false
          } catch {
            guard !Task.isCancelled, replay.request == request else { return }
            replay.data = nil
            switch error {
            case ClientError.mismatch, is DecodingError:
              replay.problem = "场次、来源、时间或数据格式未通过核对。请检查后台版本与本场日志。"
            case ClientError.oversized: replay.problem = "记录超出读取上限，未显示未核实的部分数据。"
            default: replay.problem = "本机后台未响应或记录读取失败。请重试并核对运行日志。"
            }
            replay.failed = true
          }
          guard request.query.sessionId == nil else { return }
          do { try await Task.sleep(for: .seconds(focus == .executions ? 3 : 10)) } catch { return }
        } while !Task.isCancelled
      #endif
    }

    var body: some View {
      let key = replay.request
      VStack(alignment: .leading, spacing: 16) {
        HStack(alignment: .top) {
          Heading(title: focus.rawValue, detail: "虚拟资金 · 北京时间")
          DemoDayExport(load: load)
          if replay.loaded == key.query, let session = replay.data?.session {
            Button {
              export(session)
            } label: {
              Label("导出本场记录", systemImage: "square.and.arrow.down")
            }.disabled(replay.exporting)
          }
          Button {
            replay.revision += 1
          } label: {
            Label("刷新记录", systemImage: "arrow.clockwise")
          }
        }
        if let notice = replay.exportNotice {
          Text(notice).font(.callout).fixedSize(horizontal: false, vertical: true)
        }
        if replay.failed {
          Panel("暂时无法核实会话") {
            Label(replay.problem, systemImage: "wifi.exclamationmark")
            Button("重试读取") { replay.revision += 1 }
            if !replay.selected.isEmpty {
              Button("返回最新会话") { replay.select("") }
            }
          }
        } else if replay.loaded == key.query, let data = replay.data {
          if let count = data.quarantinedSessions, count > 0 {
            Label("已隔离 \(count) 场来源或时间异常的记录。当前列表未包含这些场次。", systemImage: "exclamationmark.triangle")
              .foregroundStyle(Style.amber)
          }
          if let session = data.session {
            sessionBar(data, session)
            if focus != .executions { metrics(data) }
            if focus == .review {
              Picker("观察内容", selection: Binding(
                get: { replay.section },
                set: { choice in
                  replay.select(replay.selected)
                  replay.section = choice
                })
              ) {
                Text("交易决策时间线").tag(0)
                Text("全部事件").tag(1)
                Text("持仓与虚拟资金").tag(2)
              }.pickerStyle(.segmented).labelsHidden().frame(maxWidth: 520)
            } else if focus == .executions && replay.trace == nil {
              executionPicker
            }
            if replay.section == 0 {
              Text(data.capacityText + "  ·  最新快照，空槽不保证开仓")
                .font(.callout.monospacedDigit()).foregroundStyle(.secondary)
              timeline(data, session)
            } else if replay.section == 2 {
              DemoFundsChart(data: data).id(session.id)
              holdings(data)
            } else {
              if focus == .review, let decision = data.decision, replay.trace == nil {
                Panel("最近一次判断", "成交情况以模拟盘回执为准。") {
                  DemoEventRow(event: decision, featured: true)
                  if let id = decision.decisionId {
                    Button("追踪此决策的委托与成交") { trace(session.id, id) }
                  }
                }
              } else if focus == .review && replay.trace == nil {
                Panel("尚无决策记录") {
                  Text("本会话没有可核对的信号、模型输出或未执行原因。").foregroundStyle(.secondary)
                }
              }
              timeline(data, session)
            }
          } else {
            ContentUnavailableView(
              "暂无模拟盘会话", systemImage: "clock.arrow.circlepath",
              description: Text("启动模拟交易后，这里会显示该版本的决策和回执。"))
          }
        } else {
          ProgressView("正在读取本机记录…").controlSize(.small)
        }
      }
      .task(id: key) { await refresh(key) }
    }

    private var executionPicker: some View {
      Picker("交易记录", selection: Binding<DemoObservation.Kind>(
        get: { replay.kind ?? .order },
        set: { choice in
          replay.select(replay.selected)
          replay.kind = choice
        })
      ) {
        Text("委托状态").tag(DemoObservation.Kind.order)
        Text("逐笔成交").tag(DemoObservation.Kind.fill)
        Text("风控与未执行").tag(DemoObservation.Kind.risk)
      }.pickerStyle(.segmented).labelsHidden().frame(maxWidth: 480)
        .accessibilityIdentifier("demo.execution.kind")
    }

    private func trace(_ session: String, _ decision: String) {
      replay.select(session)
      replay.trace = decision
    }

    private func sessionBar(_ data: DemoObservation, _ session: DemoObservation.Session)
      -> some View
    {
      VStack(alignment: .leading, spacing: 9) {
        HStack {
          Menu {
            Button("跟随最新会话") { replay.select("") }
            Divider()
            ForEach(data.sessions) { item in
              Button("\(DemoTime.stamp(item.startedAt)) · \(item.id.prefix(8)) · \(item.status)") {
                replay.select(item.id)
              }
            }
          } label: {
            Label(
              (replay.selected.isEmpty ? "最新会话" : "会话复盘") + " · " + String(session.id.prefix(8)),
              systemImage: "clock.arrow.circlepath")
          }.fixedSize().help("选择最近 100 个会话中的一个，仅查看已记录的数据")
          Tag(
            name: session.source.title,
            tint: session.source == .official ? Style.teal : Style.violet)
          Tag(name: "记录状态 · " + session.status, tint: .secondary)
          Spacer(minLength: 0)
        }
        Text("开始 " + DemoTime.stamp(session.startedAt))
        if let model = session.model, model != "ProvMO-15M" {
          Text("本场模型 · " + model)
        }
        Text(
          "最近事件 \(DemoTime.stamp(session.lastAt))    距查询 \(DemoTime.age(session.lastAt, at: data.at))"
        )
        if !replay.selected.isEmpty {
          HStack {
            Label("正在复盘指定会话，自动刷新已暂停。", systemImage: "pause.circle")
              .foregroundStyle(Style.violet)
            Button("跟随最新会话") { replay.select("") }.buttonStyle(.link)
          }
        }
      }
      .font(.callout.monospacedDigit()).foregroundStyle(.secondary)
      .padding(16).frame(maxWidth: .infinity, alignment: .leading).panelSurface()
    }

    private func metrics(_ data: DemoObservation) -> some View {
      let balance = data.curve.last
      return VStack(alignment: .leading, spacing: 8) {
        LazyVGrid(
          columns: Array(repeating: GridItem(.flexible(), spacing: 12), count: 3), spacing: 12
        ) {
          Metric(name: "虚拟权益", value: balance?.equity ?? "—", caption: "USDT · 账户快照")
          Metric(name: "可用余额", value: balance?.available ?? "—", caption: "USDT")
          Metric(
            name: "浮动盈亏", value: balance?.upl ?? "—", caption: "USDT · 未实现",
            tint: balance?.upl?.hasPrefix("-") == true ? Style.loss : .primary)
        }
        if let balance {
          Text("账户快照 \(DemoTime.stamp(balance.at))    距查询 \(DemoTime.age(balance.at, at: data.at))")
          if let updated = balance.balanceAt {
            Text("余额更新 \(DemoTime.stamp(updated))    距查询 \(DemoTime.age(updated, at: data.at))")
          }
        } else {
          Text("尚无已核实的账户快照。缺失读数显示为「—」。")
        }
      }.font(.caption).foregroundStyle(.secondary)
        .padding(16).frame(maxWidth: .infinity, alignment: .leading).panelSurface()
    }

    private func results(_ totals: [DemoObservation.CoinResult]) -> some View {
      VStack(alignment: .leading, spacing: 10) {
        Text("逐币净盈亏（USDT）· 含当前毛浮动，按本场成交与账单核对").fontWeight(.medium)
        Grid(alignment: .leading, horizontalSpacing: 14, verticalSpacing: 9) {
          GridRow {
            Text("合约")
            Text("账面净额")
            Text("已实现毛额")
            Text("交易费")
            Text("资金费")
            Text("已实现净额")
            Text("压力退出后")
          }.foregroundStyle(.secondary)
          ForEach(totals) { coin in
            GridRow {
              Text(coin.symbol.replacingOccurrences(of: "-USDT-SWAP", with: "")).help(coin.symbol)
              Text(Style.pnl(coin.sessionNet)).fontWeight(.semibold)
              Text(Style.pnl(coin.grossRealized))
              Text(Style.pnl(coin.actualFees))
              Text(Style.pnl(coin.actualFunding))
              Text(Style.pnl(coin.netRealized))
              Text(Style.pnl(coin.stressExitNet))
            }
          }
        }.font(.callout.monospacedDigit()).textSelection(.enabled)
        Text("退出情景另扣标记名义的 5 bp 费用及 20 bp 冲击。未核实的旧场次不补算。").font(.caption)
      }
    }

    private func holdings(_ data: DemoObservation) -> some View {
      Panel("持仓快照", "仅显示已核实的净持仓，价格和浮动盈亏单位为 USDT。") {
        if let current = data.curve.last {
          Text(
            "普通挂单 \(current.openOrders.map(String.init) ?? "—")    策略挂单 \(current.stops.map(String.init) ?? "—")    挂单数量不能证明止损已覆盖余仓。"
          )
          .font(.callout).foregroundStyle(.secondary)
        }
        if let totals = data.symbolTotals, !totals.isEmpty {
          if focus == .funds {
            results(totals)
          } else {
            DisclosureGroup("本场逐币累计 · 含当前毛浮动，按成交与账单核对") {
              ForEach(totals) { coin in
                VStack(alignment: .leading) {
                  Text(coin.symbol + "  本场净盈亏 " + Style.pnl(coin.sessionNet) + " USDT").fontWeight(.medium)
                  Text("已实现毛额 \(Style.pnl(coin.grossRealized))   交易费 \(Style.pnl(coin.actualFees))   资金费 \(Style.pnl(coin.actualFunding))   已实现净额 \(Style.pnl(coin.netRealized))")
                    .foregroundStyle(.secondary)
                }.frame(maxWidth: .infinity, alignment: .leading)
              }
            }
          }
        }
        if let positions = data.positions, let stamp = data.positionsAt {
          Text(DemoTime.stamp(stamp)).font(.caption.monospacedDigit()).foregroundStyle(.secondary)
          if positions.isEmpty {
            Text("该时点的快照确认为空仓。")
          } else {
            ForEach(positions) { position in
              VStack(alignment: .leading, spacing: 6) {
                HStack {
                  Tag(name: position.net.hasPrefix("-") ? "空" : "多", tint: Style.violet)
                  Text(position.symbol).fontWeight(.semibold)
                  Text("净持仓 \(position.net) 张")
                  Text("当前仓净盈亏 " + Style.pnl(position.currentNet) + " USDT").fontWeight(.medium)
                }
                Text(
                  "均价 \(position.average ?? "—")   标记价 \(position.mark ?? "—")   毛浮动 \(Style.pnl(position.upl))"
                )
                .foregroundStyle(.secondary)
                Text(
                  "已实现毛额 \(Style.pnl(position.currentGross))   手续费 \(Style.pnl(position.fee))   资金费 \(Style.pnl(position.fundingFee))"
                )
                .foregroundStyle(.secondary)
                Text("平仓费估算 \(Style.pnl(position.exitEstimate)) · 冲击估算 \(Style.pnl(position.exitImpactEstimate)) · 本场压力退出后 \(Style.pnl(position.stressExitNet)) USDT。实际盈亏未扣预计费用。").font(.caption)
                if let updated = position.updatedAt {
                  Text("持仓更新 \(DemoTime.stamp(updated))").font(.caption).foregroundStyle(.secondary)
                }
              }.monospacedDigit().textSelection(.enabled)
            }
          }
        } else {
          Text("尚无已核实的持仓数据。委托与成交记录不能确认当前余仓。").foregroundStyle(.secondary)
        }
      }
    }

    private func timeline(_ data: DemoObservation, _ session: DemoObservation.Session) -> some View
    {
      let events = data.events.filter { $0.matches(replay.search) }
      let trading = replay.section == 0
      let selectedTitle = replay.trace == nil ? (replay.kind?.title ?? "会话时间线") : "关联决策与回执"
      let title = trading ? "交易决策时间线" : selectedTitle
      let caption = trading ? "按北京时间落账从新到旧。模型目标、委托状态与逐笔成交分别显示。展开扫描可核对落选币种。" : "按落账顺序从新到旧。展开记录可核对编号、时间及费用。"
      return Panel(title, caption) {
        if let id = replay.trace {
          HStack {
            Text((replay.linkedSymbol ?? "") + " · 追踪决策 " + String(id.prefix(12)) + " · 只列已关联事件")
            Spacer()
            Button("结束追踪") { replay.select(session.id) }
          }
        }
        HStack {
          if !trading && focus != .executions && replay.trace == nil {
            Menu(replay.kind?.title ?? "全部事件") {
              Button("全部事件") {
                replay.kind = nil
                replay.cursors = []
              }
              ForEach(DemoObservation.Kind.allCases, id: \.self) { kind in
                Button(kind.title) {
                  replay.kind = kind
                  replay.cursors = []
                }
              }
            }.fixedSize()
          }
          FilterField(prompt: "在本页查合约、编号或原因", text: $replay.search)
          Text("第 \(replay.cursors.count + 1) 页").font(.callout.monospacedDigit()).foregroundStyle(.secondary)
          Button("较新") { _ = replay.cursors.popLast() }.disabled(replay.cursors.isEmpty)
          Button("较早") {
            guard let last = data.events.last else { return }
            replay.selected = session.id
            replay.cursors.append(last.id)
          }.disabled(!data.more)
        }
        if events.isEmpty {
          Text(replay.search.isEmpty ? "此筛选下尚无记录。" : "本页未匹配，可调整关键词或翻页。")
            .foregroundStyle(.secondary)
        }
        ForEach(events) { event in
          Divider()
          DemoEventRow(event: event, trading: trading)
          if replay.trace == nil, let id = event.decisionId {
            Button("追踪关联事件") { trace(session.id, id) }.buttonStyle(.link)
          }
        }
      }
    }
  }

  private struct DemoEventRow: View {
    let event: DemoObservation.Event
    var featured = false
    var trading = false

    private var icon: String {
      switch event.kind {
      case .decision: return "point.3.connected.trianglepath.dotted"
      case .order: return "doc.text"
      case .fill: return "checkmark.circle"
      case .account: return "chart.xyaxis.line"
      case .risk: return "exclamationmark.triangle"
      case .session: return "clock"
      }
    }

    private var summary: some View {
      VStack(alignment: .leading, spacing: 7) {
        HStack(alignment: .firstTextBaseline, spacing: 9) {
          Label(event.title, systemImage: icon).fontWeight(.semibold)
            .foregroundStyle(event.kind == .risk ? Style.amber : Color.primary)
          if let symbol = event.symbol { Text(symbol).font(.callout) }
          Spacer(minLength: 0)
          Tag(name: event.source.title, tint: event.source == .official ? Style.teal : Style.violet)
        }
        Text(event.detail).fixedSize(horizontal: false, vertical: true)
        if trading && !event.tradeSummary.isEmpty {
          Text(event.tradeSummary).font(.callout.monospacedDigit()).lineSpacing(3)
            .fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
        }
        Text("落账 \(DemoTime.stamp(event.at))")
          .font(.caption.monospacedDigit()).foregroundStyle(.secondary)
      }
    }

    private func facts(_ items: [DemoObservation.Event.Fact]) -> some View {
      ForEach(Array(items.enumerated()), id: \.offset) { pair in
        HStack(alignment: .firstTextBaseline, spacing: 14) {
          Text(pair.element.label).foregroundStyle(.secondary).frame(
            width: 128, alignment: .leading)
          Text(pair.element.value).monospacedDigit().fixedSize(horizontal: false, vertical: true)
        }
      }.font(.callout).textSelection(.enabled)
    }

    private var details: some View {
      VStack(alignment: .leading, spacing: 8) {
        if let at = event.originAt {
          Text((event.kind == .decision ? "样本或信号时刻  " : "成交时刻  ") + DemoTime.stamp(at))
            .monospacedDigit()
        }
        if let id = event.decisionId { Text("决策号 " + id) }
        if let id = event.clientId { Text("本机原号 " + id) }
        if let id = event.orderId { Text("交易所委托号 " + id) }
        if let id = event.tradeId { Text("成交号 " + id) }
        facts(event.facts.filter { !featured || !$0.isHeadline })
      }.font(.callout).quietGroup().padding(.top, 5).textSelection(.enabled)
    }

    var body: some View {
      if featured {
        VStack(alignment: .leading, spacing: 9) {
          summary
          if let id = event.decisionId { Text("决策号 " + id) }
        if let id = event.clientId { Text("本机原号 " + id) }
        if let id = event.orderId { Text("交易所委托号 " + id) }
        if let id = event.tradeId { Text("成交号 " + id) }
        facts(event.facts.filter(\.isHeadline))
          DisclosureGroup("模型、输入窗口与时间明细") { details }
        }
      } else if event.facts.isEmpty && event.originAt == nil {
        summary
      } else {
        DisclosureGroup {
          details
        } label: {
          summary
        }
      }
    }
  }

  private struct DemoFundsChart: View {
    let data: DemoObservation

    private final class Selection: ObservableObject {
      @Published var measure = DemoObservation.Measure.equity
      @Published var symbol = ""
      @Published var highlight: Date?
    }
    @StateObject private var choice = Selection()

    var body: some View {
      let symbols = data.symbols
      let symbol = symbols.contains(choice.symbol) ? choice.symbol : (symbols.first ?? "")
      let points = data.series(choice.measure, symbol: symbol.isEmpty ? nil : symbol)
      let balance = data.curve.last
      Panel("虚拟资金与持仓", "最近 240 个快照以内。权益变化可能包含资金划转，不能直接当作策略收益。") {
        HStack {
          Picker("曲线", selection: $choice.measure) {
            ForEach(DemoObservation.Measure.allCases, id: \.self) { measure in
              Text(measure.rawValue).tag(measure)
            }
          }.pickerStyle(.segmented).labelsHidden().fixedSize()
          if choice.measure == .position && !symbols.isEmpty {
            Picker("合约", selection: Binding(get: { symbol }, set: { choice.symbol = $0 })) {
              ForEach(symbols, id: \.self) { Text($0).tag($0) }
            }.labelsHidden().fixedSize()
          }
          Spacer()
        }
        if points.isEmpty {
          Label("没有可绘制的\(choice.measure.rawValue)记录。", systemImage: "chart.xyaxis.line")
            .foregroundStyle(.secondary).frame(maxWidth: .infinity, minHeight: 110)
        } else {
          plot(points)
        }
        Divider()
        Text(
          "持仓已实现损益 \(balance?.realizedPnl ?? "—")    手续费 \(balance?.fees ?? "—")    资金费 \(balance?.fundingFee ?? "—")    USDT"
        )
        .monospacedDigit().textSelection(.enabled)
        Text("以上为当前持仓期间的累计值，未记录显示「—」。请勿与逐笔费用重复相加。展开成交记录可核对扣费、返佣和滑点估算。")
          .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
      }
      .onChange(of: choice.measure) { _, _ in choice.highlight = nil }
      .onChange(of: choice.symbol) { _, _ in choice.highlight = nil }
    }

    private func plot(_ points: [DemoObservation.Point]) -> some View {
      let low = points.map(\.y).min() ?? 0
      let high = points.map(\.y).max() ?? 0
      let pad = max(0.000001, abs(high) * 1e-9, (high - low) * 0.12)
      let color = choice.measure == .equity ? Style.teal : Style.violet
      let selected = choice.highlight.flatMap { date in
        points.min { abs($0.date.timeIntervalSince(date)) < abs($1.date.timeIntervalSince(date)) }
      }
      return VStack(alignment: .leading, spacing: 10) {
        if let point = selected ?? points.last {
          Text(
            "\(DemoTime.stamp(point.id))    \(choice.measure.rawValue)  \(point.exact) \(choice.measure.unit)"
          )
          .monospacedDigit().textSelection(.enabled)
        }
        if points.count == 1 {
          Text("仅有一个已核实时点，暂不绘制趋势。").foregroundStyle(.secondary)
        } else {
          Chart {
            ForEach(points) { point in
              LineMark(
                x: .value("时间", point.date), y: .value(choice.measure.rawValue, point.y),
                series: .value("连续区段", point.segment)
              )
              .foregroundStyle(color).lineStyle(StrokeStyle(lineWidth: 2, lineJoin: .round))
              PointMark(x: .value("时间", point.date), y: .value(choice.measure.rawValue, point.y))
                .symbolSize(10).foregroundStyle(color)
            }
            if let selected {
              RuleMark(x: .value("选中", selected.date)).foregroundStyle(.secondary.opacity(0.4))
              PointMark(x: .value("选中", selected.date), y: .value("读数", selected.y))
                .symbolSize(52).foregroundStyle(color)
            }
          }
          .chartYScale(domain: (low - pad)...(high + pad))
          .chartYAxis { AxisMarks(position: .leading, values: .automatic(desiredCount: 5)) }
          .chartXAxis {
            AxisMarks(values: .automatic(desiredCount: 4)) { mark in
              AxisGridLine()
              AxisValueLabel {
                if let date = mark.as(Date.self) {
                  Text(ShanghaiClock.timeline(date))
                }
              }
            }
          }
          .chartXSelection(value: $choice.highlight).frame(height: 190)
          .accessibilityLabel(choice.measure.rawValue + "，单位" + choice.measure.unit)
        }
      }
    }
  }
#endif
