#if os(macOS)
  import AutoSaliCore
  import Charts
  import Foundation
  import SwiftUI

  /// 只接收同一个官方会话的已核实快照，不从研究曲线或旧版账户补值。
  @MainActor struct DemoHome: View {
    let status: DemoSessionStatus
    let account: DemoSessionStatus.Balance

    var body: some View {
      VStack(alignment: .leading, spacing: 14) {
        ViewThatFits(in: .horizontal) {
          metrics(columns: 4).frame(minWidth: 720)
          metrics(columns: 2)
        }
        if let start = status.startedAt {
          VStack(alignment: .leading, spacing: 4) {
            Text("启动于 " + DemoSessionStatus.beijingTime(start) + " 北京时间")
            if let change = status.change {
              Text("权益变化从 " + DemoSessionStatus.eventTime(change.since) + " 的首笔快照计算，包含转入转出及费用。")
            }
            Text(
              "净转入 " + (status.bills?.transfers ?? "未知") + "   ·   交易费 "
                + (status.bills?.tradingFees ?? "未知") + "   ·   资金费 "
                + (status.bills?.funding ?? "未知") + "  USDT")
            if let at = status.bills?.through {
              Text("模拟交易账单截至 " + DemoSessionStatus.eventTime(at) + "，支出为负。")
            }
            if status.threeMinute == true {
              ScanSummary(status: status)
            } else if status.experiment == true, status.matchesExperiment, status.state == .running {
              Text("北京时间 · 每 3 分钟评估 · ProvMO 0.1 预测 24 小时")
              if let point = status.assessment {
                Text("本轮 " + DemoSessionStatus.beijingTime(point.assessedAt)
                  + "   ·   下次 " + DemoSessionStatus.beijingTime(point.nextAt))
                if let price = point.markPx { Text("BTC 标记价格 " + price + " USDT") }
                if let signal = point.signal, let stamp = point.generatedAt,
                  let t = point.targetStart, let end = point.targetEnd {
                  Text(signal).fontWeight(.semibold).foregroundStyle(.primary)
                  Text((point.reused == true ? "沿用预测 " : "模型生成 ")
                    + DemoSessionStatus.beijingTime(stamp) + " · 25 根已确认小时线")
                  Text("目标 " + DemoSessionStatus.beijingTime(t) + " 至 "
                    + DemoSessionStatus.beijingTime(end))
                }
                Text(point.explanation).fixedSize(horizontal: false, vertical: true)
              } else { Text("正在核对标记价格和最近完整小时线…") }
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
        Text(
          "挂单 \(account.openOrders)   ·   策略单 \(account.stops)   ·   "
            + (status.pending == true ? "委托待核实" : "无未决委托")
        )
        .font(.callout.monospacedDigit().weight(.medium))
      }
    }

    private func metrics(columns: Int) -> some View {
      LazyVGrid(
        columns: Array(
          repeating: GridItem(.flexible(), spacing: 16, alignment: .leading), count: columns),
        alignment: .leading, spacing: 10
      ) {
        Metric(name: "账户总权益", value: account.equity, caption: "虚拟 USDT")
        Metric(name: "可用资金", value: account.available, caption: "虚拟 USDT")
        Metric(
          name: "启动后权益变化", value: status.change?.amount ?? "—",
          caption: status.change.map { Style.decimal($0.percent) + "%" }
            ?? (status.startedAt == nil ? "尚未启动" : "等待第二次快照"),
          tint: tint(status.change?.amount))
        Metric(name: "持仓浮动盈亏", value: account.upl, caption: "USDT", tint: tint(account.upl))
      }
    }

    private func tint(_ value: String?) -> Color {
      guard let value, let n = Double(value), n != 0 else { return .primary }
      return n > 0 ? Style.teal : Style.loss
    }
  }

  @MainActor private struct ScanSummary: View {
    let status: DemoSessionStatus
    var body: some View {
      VStack(alignment: .leading, spacing: 5) {
        if let scan = status.threeScan {
          Text(scan.progress).font(.headline).foregroundStyle(.primary)
          if scan.scanEligible > 0 {
            ProgressView(value: Double(scan.scanVisited), total: Double(scan.scanEligible))
              .accessibilityLabel("本轮扫描进度")
          }
          Text(scan.summary)
          Text("北京时间 · 本轮 " + DemoSessionStatus.beijingTime(scan.scanAt)
            + (scan.scanDone.map { " 至 " + DemoSessionStatus.beijingTime($0) }
               ?? (status.state == .running ? " · 扫描中" : " · 扫描已中断")))
        }
        if let next = status.nextThreeAt, status.state == .running {
          TimelineView(.periodic(from: .now, by: 1)) { context in
            let seconds = max(0, Int(ceil(Double(next) / 1000 - context.date.timeIntervalSince1970)))
            Text("下次评估 " + DemoSessionStatus.beijingTime(next)
              + (seconds > 0 ? " · 还有 \(seconds) 秒" : " · 等待本轮核对"))
          }
        }
        if let order = status.recentOrder { Text(order).foregroundStyle(.primary) }
        ForEach(status.threePoints ?? []) { point in
          Text(point.instId + " · " + point.signal).fontWeight(.medium).foregroundStyle(.primary)
          if let note = point.explanation { Text(note) }
        }
      }.accessibilityIdentifier("demo.scan")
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
                Text("浮动盈亏（USDT）").gridColumnAlignment(.trailing)
              }.font(.callout.weight(.medium)).foregroundStyle(.secondary)
              ForEach(positions) { p in
                GridRow {
                  Text(p.instId + (p.pos.hasPrefix("-") ? " · 空" : " · 多"))
                  Text(p.pos)
                  Text(p.upl).foregroundStyle(p.upl.hasPrefix("-") ? Style.loss : Style.teal)
                }.monospacedDigit().textSelection(.enabled)
              }
            }
            Text(
              status.protection?.verified == true
                ? "已核对保护" : ((status.experiment == true || status.threeMinute == true) ? "请核对保护和退出回执" : "保护和退出条件待核实 · 不会自动平仓")
            )
            .font(.callout).foregroundStyle(.secondary)
          }
        } else {
          Text("持仓明细待核实").foregroundStyle(.secondary)
        }
      }
    }
  }

  @MainActor struct DemoEquity: View {
    let status: DemoSessionStatus
    var body: some View {
      Panel("账户权益趋势", "USDT · 实际采集时间（UTC）· 最多 240 个时点") {
        let series = status.trend
        if series.count < 2 {
          Text("等待下一次账户回执").foregroundStyle(.secondary)
            .frame(maxWidth: .infinity, minHeight: 72)
        } else {
          let low = series.map(\.value).min()!
          let high = series.map(\.value).max()!
          let pad = max(0.01, (high - low) * 0.12)
          Chart(series) { point in
            LineMark(
              x: .value("时间", point.date), y: .value("权益", point.value),
              series: .value("区间", point.segment)
            )
            .foregroundStyle(Style.teal).lineStyle(StrokeStyle(lineWidth: 2, lineJoin: .round))
            PointMark(x: .value("时间", point.date), y: .value("权益", point.value))
              .symbolSize(8).foregroundStyle(Style.teal)
          }
          .chartYScale(domain: (low - pad)...(high + pad))
          .chartYAxis { AxisMarks(position: .leading, values: .automatic(desiredCount: 4)) }
          .chartXAxis {
            AxisMarks(values: .automatic(desiredCount: 4)) { mark in
              AxisGridLine()
              AxisValueLabel(
                anchor: mark.index == 0
                  ? .topLeading : (mark.index + 1 == mark.count ? .topTrailing : .top)
              ) {
                if let date = mark.as(Date.self) {
                  Text(String(date.ISO8601Format().dropFirst(11).prefix(8))).fixedSize()
                }
              }
            }
          }
          .frame(height: 150)
          .accessibilityLabel("模拟专户权益，单位 USDT，按真实时刻绘制")
        }
      }
    }
  }
#endif
