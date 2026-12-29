#if os(macOS)
  import AutoSaliCore
  import Foundation
  import SwiftUI

  @MainActor struct DemoAssets: View, Equatable {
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
        LazyVGrid(columns: [GridItem(.adaptive(minimum: 208), alignment: .leading)]) {
          ForEach(assets.currencies.sorted { $0.ccy < $1.ccy }) { item in
            VStack(alignment: .leading, spacing: 3) {
              let usd = item.eqUsd ?? "—"
              amount("\(item.ccy)  ·  \(usd) USD").fontWeight(.semibold)
              amount("余额 " + (item.cashBal ?? "—"))
              amount("权益 " + (item.eq ?? "—")).foregroundStyle(.secondary)
              amount("可用 " + (item.availBal ?? "—")).foregroundStyle(.secondary)
            }.font(.callout.monospacedDigit()).textSelection(.enabled)
          }
        }
        if !positions.isEmpty {
          Divider()
          ForEach(positions.sorted { $0.instId < $1.instId }) { item in
            let usd = item.notionalUsd ?? "—"
            Text(verbatim: "\(item.instId)   ·   \(item.ownership)   ·   名义 \(usd) USD")
              .font(.callout.monospacedDigit())
          }
        }
      }.monospacedDigit().accessibilityIdentifier("demo.assets")
    }

    private func amount(_ text: String) -> some View {
      Text(text).lineLimit(1).minimumScaleFactor(0.8).help(text)
    }
  }
#endif
