import Foundation

extension DemoSessionStatus {
  public struct MarketStep: Identifiable, Equatable, Sendable {
    public let id: String
    public let value: String
    public let fraction: Double?

    init(_ title: String, _ value: String = "等待", fraction: Double? = nil) {
      self.id = title
      self.value = value
      self.fraction = fraction
    }
  }

  /// 各阶段独立上报。缺数不代表零，上一轮的收件和决策也不属于当前轮。
  public var marketSteps: [MarketStep] {
    func progress(_ title: String, _ done: Int?, _ total: Int?) -> MarketStep {
      guard let total, total > 0, let done, (0...total).contains(done) else {
        return MarketStep(title)
      }
      return MarketStep(title, "\(done) / \(total)", fraction: Double(done) / Double(total))
    }
    func current(_ target: Int?) -> Bool {
      guard let target, target > 0 else { return false }
      return target == nextTargetAt
    }
    let pool = pairPool.flatMap { $0 > 0 ? $0 : nil }
    let sameHistory = pairHistoryTarget == nil || current(pairHistoryTarget)
    let historyPool = sameHistory ? pairHistoryPool : nil
    let live = pairWarmCount
    let valuation = pairValuation == true ? "已就绪"
      : (pairValuation == false && pairWarmKnown != false ? "未就绪" : "等待")
    let recorded = current(pairRecordedAt)
    let issued = current(pairIssuedAt)
    let blocked = pairStage == "blocked"
    let prediction = issued ? "已签发" : (recorded ? "已记录" : (blocked ? "已暂停" : "等待"))
    let decision = current(pairDecisionTarget) ? (pairDecisionReason ?? "已评估")
      : (blocked || (pairStage == "observed" && !issued) ? "未签发" : "等待")
    return [
      MarketStep("合约清单", pool.map { "\($0) 个" } ?? "等待"),
      progress("已收盘分钟行情", pairReady, pool),
      progress("本轮结算", pairCurrentFeesReady, pool),
      progress("历史行情", pairHistoryReady, historyPool),
      progress("历史结算", pairFeesReady, historyPool),
      progress("风险基准（96 个周期）", live, 96),
      MarketStep("连续估值", valuation),
      progress("最新一分钟", pairTailReady, pool),
      MarketStep("预测", prediction),
      MarketStep("决策", decision),
    ]
  }
}
