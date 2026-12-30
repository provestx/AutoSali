#if os(macOS)
  import AutoSaliCore
  import Combine
  import SwiftUI
  import Charts

  struct EquityChart: View {
    let points: [EquityPoint]
    @MainActor private final class ChartSelection: ObservableObject {
      @Published var highlight: Date?
      @Published var drawdown = false
    }
    @StateObject private var selection = ChartSelection()
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private var series: [ChartSample] {
      var high = points.first?.value ?? 1
      return points.map { p in
        high = max(p.value, high)
        return ChartSample(at: p.date, y: selection.drawdown ? (p.value / high - 1) * 100 : p.value)
      }
    }

    private struct ChartSample: Identifiable {
      let at: Date
      let y: Double
      var id: Date { at }
    }

    var body: some View {
      let data = series
      let low = data.map(\.y).min() ?? 0
      let high = data.map(\.y).max() ?? 1
      let pad = max(0.01, (high - low) * 0.13)
      let line = selection.drawdown ? Style.amber : Style.teal
      let chosen = selection.highlight.flatMap { date in
        data.min { abs($0.at.timeIntervalSince(date)) < abs($1.at.timeIntervalSince(date)) }
      }
      VStack(alignment: .leading, spacing: 14) {
        HStack {
          if let sample = chosen ?? data.last {
            Text(chosen == nil ? "期末" : "选中时点").font(.callout.weight(.medium))
            Text(ShanghaiClock.short(sample.at) + " 北京时间").foregroundStyle(
              .secondary)
            Text(Style.money(sample.y) + (selection.drawdown ? " %" : " USDT")).fontWeight(
              .semibold
            )
            .monospacedDigit()
            if chosen != nil {
              Button("回到期末") { selection.highlight = nil }.buttonStyle(.link)
            }
          }
          Spacer()
          Picker("曲线", selection: $selection.drawdown) {
            Text("权益").tag(false)
            Text("回撤").tag(true)
          }.labelsHidden().pickerStyle(.segmented).fixedSize()
        }
        Chart {
          ForEach(data) { point in
            AreaMark(
              x: .value("时间", point.at), yStart: .value("底线", selection.drawdown ? 0 : low - pad),
              yEnd: .value("数值", point.y)
            )
            .foregroundStyle(
              LinearGradient(
                colors: [line.opacity(0.20), line.opacity(0.015)], startPoint: .top,
                endPoint: .bottom))
            LineMark(x: .value("时间", point.at), y: .value("数值", point.y))
              .foregroundStyle(line).lineStyle(StrokeStyle(lineWidth: 2, lineJoin: .round))
          }
          if let selected = chosen {
            RuleMark(x: .value("选中", selected.at)).foregroundStyle(.secondary.opacity(0.35))
            PointMark(x: .value("选中", selected.at), y: .value("数值", selected.y))
              .foregroundStyle(line).symbolSize(60)
          }
        }
        .chartYScale(domain: (low - pad)...(high + pad))
        .chartYAxis { AxisMarks(position: .leading, values: .automatic(desiredCount: 5)) }
        .chartXAxis {
          AxisMarks(values: .automatic(desiredCount: 6)) { mark in
            AxisGridLine().foregroundStyle(.primary.opacity(0.05))
            AxisValueLabel { if let date = mark.as(Date.self) { Text(ShanghaiClock.day(date)) } }
          }
        }
        .chartXSelection(value: $selection.highlight)
        .frame(height: 230)
        .animation(reduceMotion ? nil : .easeInOut(duration: 0.2), value: selection.drawdown)
      }
    }
  }

  struct Overview: View {
    @EnvironmentObject var model: ConsoleModel
    var body: some View {
      if let s = model.snapshot, let study = model.study, let c = model.experiment {
        if model.connected, let checks = s.checks {
          ReadinessPanel(checks: checks, snapshot: s)
        }
        HStack(alignment: .top) {
          Heading(
            title: "\(study.period) · 组合 \(c.id)",
            detail: "\(Style.date(study.start)) — \(Style.date(study.end))    北京时间 · 离线组合回放")
          Tag(name: c.locked ? "期末三级锁定" : "期末无三级锁定", tint: c.locked ? Style.amber : Style.teal)
        }
        LazyVGrid(
          columns: Array(repeating: GridItem(.flexible(minimum: 122), spacing: 12), count: 4),
          spacing: 12
        ) {
          Metric(
            name: "扣费净收益率", value: Style.percent(c.net),
            caption: c.curve?.last.map { "期末 \(Style.money($0.value)) USDT" } ?? "无期末权益",
            tint: c.net < 0 ? Style.loss : Style.teal)
          Metric(name: "最大回撤", value: Style.percent(c.drawdown), caption: "按分钟权益计算")
          Metric(name: "开仓成交", value: "\(c.trades) 笔", caption: "其中 \(c.partial) 笔部分成交")
          Metric(name: "累计手续费", value: Style.money(c.fees), caption: "USDT · 模型估算")
        }.padding(16).panelSurface()
        Panel("组合路径", "初始权益 10,000 USDT。曲线为抽样数据，最大回撤按完整分钟数据计算。") {
          EquityChart(points: c.curve ?? []).id(study.period + c.id)
        }
        Panel("服务状态", "研究结果与账户状态分开显示。未核实的账户不显示资产数值。") {
          HStack {
            if model.connected && s.accountVerified {
              Label("模拟专户 · 只读", systemImage: "person.crop.circle.badge.checkmark")
            } else {
              Label(
                s.accountRequested == true ? "模拟专户读数待核实" : "未接入模拟专户",
                systemImage: "person.crop.circle.badge.questionmark")
            }
            Spacer()
            Tag(
              name: model.connected && s.marketOnline ? "公开行情接收中" : "公开行情未连接",
              tint: model.connected && s.marketOnline ? Style.teal : .secondary)
          }
          if model.connected, let a = s.account {
            Divider()
            AccountReadout(account: a)
          }
          if model.connected && s.marketOnline && !s.marks.isEmpty {
            Divider()
            Text("最近标记价 · \(Style.date(s.marketAt))").foregroundStyle(.secondary).font(.caption)
            LazyVGrid(
              columns: [GridItem(.adaptive(minimum: 180), alignment: .leading)],
              alignment: .leading, spacing: 10
            ) {
              ForEach(s.marks.keys.sorted(), id: \.self) { key in
                HStack {
                  Text(key.replacingOccurrences(of: "-USDT-SWAP", with: "")).fontWeight(.medium)
                  Text(Style.decimal(s.marks[key] ?? "")).monospacedDigit().foregroundStyle(
                    .secondary)
                }
              }
            }
          }
        }
        Panel("研究限制") {
          Text("历史合约资格与完整盘口尚未还原。撮合以分钟行情近似，不能据此验证秒级保护或实盘成交。九组参数均未启用。")
            .foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
        }
      } else {
        Unavailable()
      }
    }
  }

  struct PoolView: View {
    @EnvironmentObject var model: ConsoleModel
    @MainActor private final class PoolFilters: ObservableObject {
      @Published var query = ""
      @Published var side = 0
      @Published var searchOnly = false
      @Published var live = true
    }
    @StateObject private var filters = PoolFilters()

    private var live: Bool { model.connected && model.snapshot?.checks != nil && filters.live }
    private var current: Observation? {
      guard let snapshot = model.snapshot, let data = snapshot.board,
        data.current(at: Int(Date().timeIntervalSince1970 * 1000), marketAt: snapshot.marketAt)
      else { return nil }
      return data
    }
    private var filtered: [Ranking] {
      let rows = (live ? current?.ranks : model.study?.ranks) ?? []
      return rows.filter {
        (filters.query.isEmpty || $0.symbol.localizedCaseInsensitiveContains(filters.query))
          && (!filters.searchOnly || $0.side != 0)
      }
      .sorted { a, b in
        let x = filters.side == 1 ? a.long : filters.side == -1 ? a.short : max(a.long, a.short)
        let y = filters.side == 1 ? b.long : filters.side == -1 ? b.short : max(b.long, b.short)
        return x == y ? a.symbol < b.symbol : x > y
      }
    }

    var body: some View {
      HStack {
        Heading(
          title: "观察币池",
          detail: live
            ? (current.map { "公开观察 · " + Style.date($0.closeAt) + " 收盘 · 未核实专户可用性" }
              ?? "公开观察 · 等待已收盘数据")
            : "\(model.period)最后一小时 · 冻结研究快照")
        if model.connected && model.snapshot?.checks != nil {
          Picker("数据来源", selection: $filters.live) {
            Text("本轮观察").tag(true)
            Text("研究快照").tag(false)
          }.pickerStyle(.segmented).labelsHidden().frame(width: 190)
        }
      }
      HStack {
        FilterField(prompt: "搜索合约", text: $filters.query).frame(maxWidth: 230)
        Toggle("只看突破", isOn: $filters.searchOnly)
        Spacer()
        Picker("排序", selection: $filters.side) {
          Text("综合").tag(0)
          Text("多头").tag(1)
          Text("空头").tag(-1)
        }.pickerStyle(.segmented).frame(width: 210).labelsHidden()
      }
      let poolCount = (live ? current?.ranks : model.study?.ranks)?.count ?? 0
      Panel("评分排名  ·  \(filtered.count) / \(poolCount)", "小时评分独立于 900 秒信号。分数范围 0–100，严格突破前 24 根完整小时线且 ≥ 75 分才标记候选。") {
        if live && current == nil {
          Label("名单、行情或评分尚未就绪。请查看总览中的检查结果。", systemImage: "clock").foregroundStyle(.secondary)
        } else if filtered.isEmpty {
          HStack {
            Text("没有匹配的合约").foregroundStyle(.secondary)
            Button("清除筛选") { filters.query = ""; filters.searchOnly = false }
          }
        } else {
          Grid(alignment: .leading, horizontalSpacing: 19, verticalSpacing: 13) {
            GridRow {
              Text("排名")
              Text("合约")
              Text("收盘价")
              Text("多头")
              Text("空头")
              Text("信号")
            }.font(.caption).foregroundStyle(.secondary)
            Divider()
            ForEach(Array(filtered.enumerated()), id: \.element.id) { idx, r in
              GridRow {
                Text("\(idx+1)").foregroundStyle(.secondary)
                Text(r.symbol.replacingOccurrences(of: "-SWAP", with: "")).fontWeight(.medium)
                Text(Style.decimal(r.close)).monospacedDigit().textSelection(.enabled)
                score(r.long, Style.teal)
                score(r.short, Style.violet)
                if r.side == 0 {
                  Text("—").foregroundStyle(.secondary)
                } else {
                  Tag(
                    name: r.side == 1 ? "做多" : "做空", tint: r.side == 1 ? Style.teal : Style.violet)
                }
              }
            }
          }
        }
      }
    }

    func score(_ value: Double, _ color: Color) -> some View {
      HStack(spacing: 8) {
        ProgressView(value: value, total: 100).progressViewStyle(.linear).tint(color).frame(
          minWidth: 42)
        Text(String(format: "%.1f", value)).monospacedDigit().frame(width: 42, alignment: .trailing)
      }.frame(maxWidth: .infinity)
    }
  }

  struct OrdersView: View {
    @EnvironmentObject var model: ConsoleModel
    @MainActor private final class OrderFilters: ObservableObject {
      @Published var query = ""
      @Published var filledOnly = false
    }
    @StateObject private var filters = OrderFilters()
    var body: some View {
      Heading(title: "离线回放 · 委托与成交", detail: "\(model.period) · \(model.group) · 仅显示最近的离线回放明细，金额以 USDT 计")
      HStack {
        FilterField(prompt: "查找合约或编号", text: $filters.query).frame(maxWidth: 240)
        Toggle("只看有成交的委托", isOn: $filters.filledOnly)
        Spacer()
      }
      let records = (model.experiment?.orders ?? []).reversed().filter { row in
        let matches =
          filters.query.isEmpty || row.symbol.localizedCaseInsensitiveContains(filters.query)
          || row.id.localizedCaseInsensitiveContains(filters.query)
        return matches && (!filters.filledOnly || Decimal(string: row.qty) != .zero)
      }
      if records.isEmpty {
        ContentUnavailableView {
          Label("无匹配记录", systemImage: "tray")
        } description: {
          Text("请检查所选研究区间、组合和筛选条件。")
        } actions: {
          if !filters.query.isEmpty || filters.filledOnly {
            Button("清除筛选") { filters.query = ""; filters.filledOnly = false }
          }
        }
      } else {
        Panel("最近记录  ·  \(records.count)", "展开可核对委托编号、手续费与成交后净仓。") {
          LazyVStack(alignment: .leading, spacing: 13) {
            ForEach(records) { r in
              DisclosureGroup {
                HStack {
                  Text(r.id).textSelection(.enabled)
                  Spacer()
                  Text("费用 \(Style.decimal(r.fee))  ·  净仓 \(Style.decimal(r.remaining)) 张")
                }.font(.caption.monospacedDigit()).foregroundStyle(.secondary).padding(.vertical, 8)
              } label: {
                HStack(spacing: 10) {
                  Text(Style.date(r.at)).foregroundStyle(.secondary).frame(
                    width: 112, alignment: .leading)
                  Text(r.symbol.replacingOccurrences(of: "-SWAP", with: "")).fontWeight(.medium)
                    .frame(minWidth: 100, alignment: .leading)
                  Tag(name: r.side, tint: r.side == "买入" ? Style.teal : Style.violet)
                  Text(r.reason)
                  Spacer()
                  Text(Style.decimal(r.qty) + " 张")
                  Text(Decimal(string: r.qty) == .zero ? "未成交" : "@ " + Style.decimal(r.price))
                    .frame(width: 112, alignment: .trailing)
                }.monospacedDigit()
              }
              Divider()
            }
          }
        }
      }
    }
  }

  struct AccountReadout: View {
    let account: Account
    var body: some View {
      TimelineView(.periodic(from: .now, by: 2)) { context in
        let age = context.date.timeIntervalSince1970 - Double(account.receivedAt) / 1000
        if age < 0 || age >= 30 {
          Label("模拟专户读数已过期，等待刷新", systemImage: "clock.badge.exclamationmark").foregroundStyle(
            Style.amber)
        } else {
          VStack(alignment: .leading, spacing: 12) {
            HStack {
              Text("USDT 权益  " + Style.decimal(account.equity)).bold()
              Spacer()
              Text("可用余额  " + Style.decimal(account.available))
              Spacer()
              Text("逐仓合约 \(account.instruments) 个")
            }.monospacedDigit()
            Text(
              "只读采集  \(Style.date(account.receivedAt))    余额更新  \(Style.date(account.balanceAt))"
            ).font(.caption).foregroundStyle(.secondary)
            if account.pendingReview {
              Label("发现专户敞口或挂单，待核对归属，管理端不会接管", systemImage: "exclamationmark.triangle")
                .foregroundStyle(Style.amber)
            }
            ForEach(Array(account.positions.enumerated()), id: \.offset) { pair in
              let pos = pair.element
              Text("\(pos.symbol)    净仓 \(pos.net) 张    均价 \(pos.average)").monospacedDigit()
            }
            ForEach(Array(account.orders.enumerated()), id: \.offset) { pair in
              let order = pair.element
              Text(
                "\(order.symbol)    \(order.kind)挂单    \(order.side) \(order.qty)    \(order.reduce ? "只减仓":"待核对")"
              )
            }
          }.privacySensitive()
        }
      }
    }
  }
#endif
