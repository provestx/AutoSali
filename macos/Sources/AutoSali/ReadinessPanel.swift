#if os(macOS)
  import SwiftUI
  import AutoSaliCore

  struct ReadinessPanel: View {
    @EnvironmentObject var model: ConsoleModel
    let checks: [CheckItem]
    let snapshot: Snapshot
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
      Panel("离线发单准备", "仅演练账本 · 检查结果不授予模拟盘权限。官方模拟会话状态请单独核对。") {
        VStack(alignment: .leading, spacing: 12) {
          ForEach(checks) { item in
            HStack(alignment: .firstTextBaseline, spacing: 12) {
              Image(systemName: item.passed ? "checkmark.circle.fill" : "circle.dashed")
                .foregroundStyle(item.passed ? Style.teal : Style.amber)
                .accessibilityLabel(item.passed ? "已核对" : "待核实")
              Text(item.name).fontWeight(.medium).frame(width: 115, alignment: .leading)
              Text(item.detail).foregroundStyle(.secondary).fixedSize(
                horizontal: false, vertical: true)
            }.accessibilityElement(children: .combine)
          }
        }
        .animation(reduceMotion ? nil : .easeInOut(duration: 0.18), value: checks.map(\.passed))
        Divider()
        HStack {
          Label("行情更新  " + Style.date(snapshot.marketAt), systemImage: "waveform.path.ecg")
            .monospacedDigit().foregroundStyle(.secondary)
          Spacer()
          Button("查看评分") { model.page = .pool }
          Button("风险与演练") { model.page = .risk }.buttonStyle(.borderedProminent)
        }
      }
    }
  }

  struct DispatchPanel: View {
    @EnvironmentObject var model: ConsoleModel
    let drill: Drill?
    var body: some View {
      Panel("双向发单检查", "使用独立构造账本。先预占预算，再模拟回执丢失、重连和部分成交，最后按余仓退出。") {
        if let result = drill, result.complete {
          Grid(alignment: .leading, horizontalSpacing: 24, verticalSpacing: 12) {
            GridRow {
              Text("方向")
              Text("委托")
              Text("成交")
              Text("止损覆盖")
              Text("只减仓")
              Text("余仓")
            }.foregroundStyle(.secondary)
            ForEach(result.legs) { leg in
              GridRow {
                Tag(
                  name: leg.direction + "仓", tint: leg.direction == "多" ? Style.teal : Style.violet)
                Text(leg.requested)
                Text(leg.filled)
                Text(leg.protected)
                Text(leg.reduced)
                Text(leg.remaining)
              }.help("离线意图 " + leg.id)
            }
          }.monospacedDigit()
        }
        HStack {
          if let result = drill, result.complete {
            Label(
              "离线通过 · " + Style.date(result.at) + " · 单位为张", systemImage: "checkmark.circle.fill"
            )
            .foregroundStyle(Style.teal)
          } else {
            Text(drill == nil ? "尚未运行" : "上次演练未完成，请复核日志").foregroundStyle(.secondary)
          }
          Spacer()
          Button("运行双向检查") { model.perform(.drill) }.buttonStyle(.borderedProminent).disabled(
            model.disabled)
        }
      }
    }
  }
#endif
