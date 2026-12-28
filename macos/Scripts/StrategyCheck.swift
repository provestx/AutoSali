import AutoSaliCore
import Foundation

#if STRATEGY_WINDOW
  import SwiftUI
  @main struct StrategyWindow: App {
    var body: some Scene {
      Window("交易策略 · 离线试用", id: "strategies") {
        let root = URL(fileURLWithPath: CommandLine.arguments[1])
        ScrollView {
          StrategyLibraryView(
            client: StrategyClient(root: root, home: root.appendingPathComponent("isolated"))
          )
          .padding(20)
        }.frame(minWidth: 640, minHeight: 520)
      }
    }
  }
#else
  @main struct StrategyCheck {
    static func main() async throws {
      let root = URL(fileURLWithPath: CommandLine.arguments[1])
      let home = root.appendingPathComponent("isolated")
      let local = StrategyClient(root: URL(fileURLWithPath: CommandLine.arguments[2]), home: home)
      let first = try await local.run(.status)
      guard let baseline = first.rows.first, first.selected == nil, baseline.installed,
        baseline.rule.id == "conservative"
      else { throw ClientError.mismatch }
      let chosen = try await local.run(first.confirmation(.select, row: baseline))
      guard chosen.choice?.id == baseline.id else { throw ClientError.mismatch }
      let client = StrategyClient(root: root, home: home)
      let offers = try await client.run(.check)
      let exits = CommandLine.arguments.last == "v4"
      if exits {
        guard offers.revision == 4, offers.rows.count == 14,
          offers.rows.filter({ $0.rule.exits && $0.rule.exitSummary != nil }).count == 4
        else { throw ClientError.mismatch }
      }
      guard offers.available == (exits ? 13 : 2),
        let balanced = offers.rows.first(where: { $0.rule.id == "balanced" && $0.rule.exits == exits }),
        !balanced.installed, (try? offers.confirmation(.select, row: balanced)) == nil
      else { throw ClientError.mismatch }
      let installed = try await client.run(offers.confirmation(.install, row: balanced))
      guard installed.choice?.id == baseline.id, installed.available == offers.available - 1,
        let ready = installed.rows.first(where: { $0.id == balanced.id }), ready.installed
      else { throw ClientError.mismatch }
      let selected = try await client.run(installed.confirmation(.select, row: ready))
      guard selected.choice?.id == balanced.id, selected.previous == baseline.id
      else { throw ClientError.mismatch }
      if exits {
        guard selected.choice?.rule.takeProfitBps == 80, selected.choice?.rule.stopLossBps == 40,
          selected.choice?.rule.thresholds.contains("止盈 0.8% · 止损 0.4%") == true
        else { throw ClientError.mismatch }
        print("策略 0.4 离线联调通过 · 四档止盈止损与旧版共存")
      }
      let restored = try await local.run(selected.confirmation(.rollback, row: baseline))
      let refreshed = try await local.run(.status)
      guard restored.choice?.id == baseline.id, refreshed.token == restored.token
      else { throw ClientError.mismatch }
      print("策略组件离线联调通过 · 本机读取、检查、下载、选择、回退与刷新")
    }
  }
#endif
