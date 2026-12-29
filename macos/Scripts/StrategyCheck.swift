import AutoSaliCore
import Foundation

#if STRATEGY_WINDOW
  import SwiftUI
  @main @MainActor struct StrategyWindow: App {
    @StateObject private var desk: StrategyDesk

    init() {
      let root = URL(fileURLWithPath: CommandLine.arguments[1])
      let client = StrategyClient(root: root, home: root.appendingPathComponent("isolated"))
      _desk = StateObject(wrappedValue: StrategyDesk(client: client))
    }

    var body: some Scene {
      Window("交易策略 · 离线试用", id: "strategies") {
        ScrollView {
          StrategyLibraryView(desk: desk).padding(20).onAppear { desk.refresh() }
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
      guard first.rows.isEmpty, first.choice == nil else { throw ClientError.mismatch }
      let client = StrategyClient(root: root, home: home)
      let offers = try await client.run(.check)
      guard offers.revision == 4, offers.available == 8, offers.rows.count == 8,
        offers.options(.current).count == 4, offers.options(.previous).count == 4,
        let current = offers.options(.current).first(where: { $0.rule.id == "balanced" }),
        let previous = offers.options(.previous).first(where: { $0.rule.id == "balanced" }),
        current.rule.thresholds.contains("止盈 0.8% · 止损 0.4%"),
        previous.rule.exitSummary == nil, (try? offers.confirmation(.select, row: current)) == nil
      else { throw ClientError.mismatch }
      var state = offers
      for entry in [current, previous] {
        let installed = try await client.run(state.confirmation(.install, row: entry))
        guard installed.selected == state.selected, installed.available == state.available - 1,
          let ready = installed.rows.first(where: { $0.id == entry.id }), ready.installed
        else { throw ClientError.mismatch }
        state = try await local.run(installed.confirmation(.select, row: ready))
        guard state.choice?.id == entry.id else { throw ClientError.mismatch }
      }
      guard let target = state.options(.current).first(where: { $0.id == current.id }),
        state.previous == current.id else { throw ClientError.mismatch }
      let restored = try await local.run(state.confirmation(.rollback, row: target))
      let refreshed = try await local.run(.status)
      guard restored.choice?.id == current.id, refreshed.token == restored.token
      else { throw ClientError.mismatch }
      print("策略 0.4 与 0.3 离线联调通过 · 检查、下载、选择、回退与刷新")
    }
  }
#endif
