#if os(macOS)
  import AutoSaliCore
  import Charts
  import Combine
  import Foundation
  import SwiftUI

  @MainActor struct DemoEquity: View, Equatable {
    private final class Selection: ObservableObject {
      @Published var period = DemoEquityPeriod.fifteen {
        didSet {
          time = nil
          failed = false
        }
      }
      @Published var time: Date?
      @Published var history: DemoEquityHistory?
      @Published var failed = false
    }
    @StateObject private var selection = Selection()
    let status: DemoSessionStatus

    nonisolated static func == (lhs: Self, rhs: Self) -> Bool {
      lhs.status.verified == rhs.status.verified && lhs.status.source == rhs.status.source
        && lhs.status.sessionId == rhs.status.sessionId
        && lhs.status.startedAt == rhs.status.startedAt
        && (lhs.status.account == nil) == (rhs.status.account == nil)
        && lhs.status.change?.since == rhs.status.change?.since
        && lhs.status.series == rhs.status.series
    }

    var body: some View {
      let window = DemoEquityWindow(
        status: status, period: selection.period, history: selection.history)
      let highlight = window.nearest(selection.time)
      VStack(alignment: .leading, spacing: 12) {
        header
        if let first = window.points.first, let last = window.points.last {
          let point = highlight ?? last
          ViewThatFits(in: .horizontal) {
            HStack(spacing: 14) {
              reading(point, selected: highlight != nil).fixedSize()
              Spacer(minLength: 0)
              change(window).fixedSize()
            }
            VStack(alignment: .leading, spacing: 6) {
              reading(point, selected: highlight != nil)
              change(window)
            }
          }
          if first.id != last.id {
            plot(window.points, highlight: highlight)
            let span =
              ShanghaiClock.timeline(first.date) + " – " + ShanghaiClock.timeline(last.date)
            Text("北京时间  ·  " + span + (window.sampled ? "  ·  按时段保留高低点" : ""))
              .font(.caption.monospacedDigit()).foregroundStyle(.secondary)
          } else {
            waiting("此时段只有一条记录，等待下一次账户回执")
          }
        } else {
          waiting("等待本场账户回执")
        }
      }
      .padding(18).frame(maxWidth: .infinity, alignment: .leading).panelSurface()
      .accessibilityIdentifier("demo.equity")
      // 新快照每几秒抵达，不应反复取消同一时段的读库任务。
      .task(id: selection.failed ? nil : window.query.map { _ in selection.period }) {
        guard !selection.failed, let query = window.query else { return }
        do {
          let history = try await Client().demoEquity(query)
          if !Task.isCancelled { selection.history = history }
        } catch {
          if !Task.isCancelled { selection.failed = true }
        }
      }
    }

    private var header: some View {
      ViewThatFits(in: .horizontal) {
        HStack {
          SectionTitle(name: "账户权益趋势")
          Spacer(minLength: 16)
          periods.pickerStyle(.segmented).fixedSize()
        }
        HStack {
          SectionTitle(name: "账户权益趋势")
          Spacer()
          periods.pickerStyle(.menu).fixedSize()
        }
      }
    }

    private var periods: some View {
      Picker("查看时段", selection: $selection.period) {
        ForEach(DemoEquityPeriod.allCases, id: \.self) { period in
          Text(period.title).tag(period)
        }
      }.labelsHidden().accessibilityLabel("权益时段").accessibilityIdentifier("demo.equity.period")
    }

    private func waiting(_ text: String) -> some View {
      Text(text).foregroundStyle(.secondary).frame(maxWidth: .infinity, minHeight: 150)
    }

    private func reading(_ point: DemoEquityWindow.Point, selected: Bool) -> some View {
      HStack(spacing: 8) {
        Text(Style.money(point.value) + " USDT")
          .font(.system(size: 18, weight: .semibold)).help(point.equity + " USDT")
        Text((selected ? "选中 " : "最新 ") + ShanghaiClock.timeline(point.date))
          .font(.callout).foregroundStyle(.secondary)
        if selected {
          Button("回到最新") { selection.time = nil }.buttonStyle(.link)
        }
      }.monospacedDigit()
    }

    @ViewBuilder private func change(_ window: DemoEquityWindow) -> some View {
      if window.query != nil {
        if selection.failed {
          HStack {
            Text("历史暂不可用，仅显示近期记录").foregroundStyle(.secondary)
            Button("重试") { selection.failed = false }.buttonStyle(.link)
          }
        } else {
          Text("正在读取本场历史…").foregroundStyle(.secondary)
        }
      } else if let amount = window.change {
        let sign = amount > 0 ? "+" : ""
        let value = amount.formatted(.number.precision(.fractionLength(2...6)))
        HStack(spacing: 7) {
          Text("区间变化").foregroundStyle(.secondary)
          Text(sign + value + " USDT").fontWeight(.semibold)
            .foregroundStyle(amount == 0 ? Color.primary : amount > 0 ? Style.teal : Style.loss)
        }.monospacedDigit().help("按显示的首尾权益计算，变化可能包含划转。")
      }
    }

    private func plot(_ points: [DemoEquityWindow.Point], highlight: DemoEquityWindow.Point?)
      -> some View
    {
      let low = points.map(\.value).min() ?? 0
      let high = points.map(\.value).max() ?? 0
      let pad = max(0.01, (high - low) * 0.12)
      let showDate =
        (points.last?.id ?? 0) - (points.first?.id ?? 0) >= 3_600_000
        && points.first.map { ShanghaiClock.day($0.date) }
          != points.last.map { ShanghaiClock.day($0.date) }
      return Chart {
        if let first = points.first {
          RuleMark(y: .value("期初权益", first.value))
            .lineStyle(StrokeStyle(lineWidth: 1, dash: [4, 4]))
            .foregroundStyle(Color.secondary.opacity(0.4))
        }
        ForEach(points) { point in
          LineMark(
            x: .value("时间", point.date), y: .value("权益", point.value),
            series: .value("区间", point.segment)
          )
          .foregroundStyle(Style.teal).lineStyle(StrokeStyle(lineWidth: 2, lineJoin: .round))
          PointMark(x: .value("时间", point.date), y: .value("权益", point.value))
            .symbolSize(points.count > 90 ? 4 : 10).foregroundStyle(Style.teal)
        }
        if let highlight {
          RuleMark(x: .value("时刻", highlight.date)).foregroundStyle(Color.secondary.opacity(0.5))
        }
        if let focus = highlight ?? points.last {
          PointMark(x: .value("时刻", focus.date), y: .value("权益", focus.value))
            .foregroundStyle(Style.teal).symbolSize(48)
        }
      }
      .chartXSelection(value: $selection.time)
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
              Text(showDate ? ShanghaiClock.short(date) : ShanghaiClock.tick(date)).fixedSize()
            }
          }
        }
      }
      .frame(height: 170)
      .accessibilityLabel("模拟专户 USDT 权益，按北京时间绘制，虚线为区间首笔权益")
    }
  }
#endif
