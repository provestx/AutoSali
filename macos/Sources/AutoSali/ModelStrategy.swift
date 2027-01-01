#if os(macOS)
  import AutoSaliCore
  import Combine
  import SwiftUI

  @MainActor final class StrategyPanelState: ObservableObject {
    @Published var expanded = false
  }

  @MainActor struct ModelStrategy: View {
    @EnvironmentObject private var console: ConsoleModel
    @ObservedObject var desk: ReleaseDesk

    var body: some View {
      Panel("交易策略", FlowCheck.displayedName + " · 每 15 分钟评估一次") {
        if let status = console.demoStatus, let plan = status.frozenPair,
          plan.version == FlowCheck.displayedVersion, status.state != .ended {
          Text("本次会话 · " + plan.strategy).fontWeight(.medium)
          Text(plan.budget)
        } else if let flow = desk.flow {
          Label(flow.strategy, systemImage: "checkmark.seal")
          Text(flow.operators ? "已随模型安装。启动前可设置席位上限。" : "安装模型时将一并安装此策略。")
        } else {
          Text("检查模型后可查看对应的策略。").foregroundStyle(.secondary)
          Button("查看模型") { console.page = .provmo }
        }
        Text("从符合条件的合约中选择多仓和空仓。预计收益不足以覆盖费用时不开仓。")
          .font(.callout).foregroundStyle(.secondary)
      }
    }
  }
#endif
