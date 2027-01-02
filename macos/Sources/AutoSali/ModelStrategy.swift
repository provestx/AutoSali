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
      Panel("交易策略", desk.name(for: console.demoStatus) + " · 每 15 分钟评估一次") {
        if let status = console.demoStatus, let plan = status.frozenPair,
          status.state != .ended {
          Text("本次会话 · " + plan.strategy).fontWeight(.medium)
          Text(plan.budget)
        } else if let flow = desk.flow {
          if console.demo.pairSelection == flow, console.demo.hasModuleSelection {
            Label(console.demo.moduleOption?.label ?? flow.strategy, systemImage: "checkmark.seal")
          } else {
            Text("请在模拟盘会话中查看已选策略。")
          }
          Text(flow.operators ? "启动前可设置持仓上限。" : "安装模型时将一并安装此策略。")
        } else {
          Text("模型载入后可查看对应的策略。").foregroundStyle(.secondary)
          Button("查看模型") { console.page = .provmo }
        }
        Text(console.demo.selectedPair?.module?.bounded != nil ? "按确认的成本缺口上限筛选，预计净收益为负时也可能开仓。" : "从符合条件的合约中选择多仓和空仓。预计收益不足以覆盖费用时不开仓。")
          .font(.callout).foregroundStyle(.secondary)
      }
    }
  }
#endif
