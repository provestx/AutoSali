#if os(macOS)
  import AutoSaliCore
  import Foundation
  import SwiftUI

  @MainActor struct DemoAssets: View {
    let assets: DemoSessionStatus.Assets
    let positions: [DemoSessionStatus.Position]

    private var gross: String {
      if let reported = assets.notionalUsd {
        return Style.decimal(reported) + " USD"
      }
      guard !positions.isEmpty else { return "空仓" }
      var total = Decimal.zero
      for position in positions {
        guard let raw = position.notionalUsd,
          let amount = Decimal(string: raw, locale: Locale(identifier: "en_US_POSIX"))
        else { return "待核实" }
        total += abs(amount)
      }
      return Style.decimal(NSDecimalNumber(decimal: total).stringValue) + " USD"
    }

    private var summary: String {
      let total = assets.totalEq.map { Style.decimal($0) + " USD" } ?? "待核实"
      return "模拟账户总权益 " + total + "   ·   合约名义总额 " + gross
    }

    var body: some View {
      Panel(summary, "币种估值已计入总权益。仅用 USDT 计算预算，余额不占合约席位。") {
        LazyVGrid(columns: [GridItem(.adaptive(minimum: 175), alignment: .leading)]) {
          ForEach(assets.currencies) { item in
            VStack(alignment: .leading, spacing: 3) {
              Text(item.ccy + "  ·  " + (item.eqUsd ?? "—") + " USD").fontWeight(.semibold)
              Text("余额 " + (item.cashBal ?? "—"))
              Text("权益 " + (item.eq ?? "—") + "  可用 " + (item.availBal ?? "—"))
                .foregroundStyle(.secondary)
            }.font(.callout.monospacedDigit()).textSelection(.enabled)
          }
        }
        if !positions.isEmpty {
          Divider()
          ForEach(positions) { item in
            Text(item.instId + "   ·   " + item.ownership + "   ·   名义 " + (item.notionalUsd ?? "—") + " USD")
              .font(.callout.monospacedDigit())
          }
        }
      }.accessibilityIdentifier("demo.assets")
    }
  }
#endif
