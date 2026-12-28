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
      guard offers.available == 2,
        let balanced = offers.rows.first(where: { $0.rule.id == "balanced" }),
        !balanced.installed, (try? offers.confirmation(.select, row: balanced)) == nil
      else { throw ClientError.mismatch }
      let installed = try await client.run(offers.confirmation(.install, row: balanced))
      guard installed.choice?.id == baseline.id, installed.available == 1,
        let ready = installed.rows.first(where: { $0.id == balanced.id }), ready.installed
      else { throw ClientError.mismatch }
      let selected = try await client.run(installed.confirmation(.select, row: ready))
      guard selected.choice?.id == balanced.id, selected.previous == baseline.id
      else { throw ClientError.mismatch }
      let restored = try await local.run(selected.confirmation(.rollback, row: baseline))
      let refreshed = try await local.run(.status)
      guard restored.choice?.id == baseline.id, refreshed.token == restored.token
      else { throw ClientError.mismatch }
      print("策略组件离线联调通过 · 本机读取、检查、下载、选择、回退与刷新")
    }
  }
#endif
