import Foundation

extension DemoResearch {
  // 旧版固定 900 秒策略没有独立的意图包。两代均不能复用 180 秒的参数或续持摘要。
  static let legacyFifteenContract = "d4750a9fe151a0496f0b2996e69e67d6d3f24b9b45f5cd46f2edc23f3bd452b3"
  static let fifteenIdentity: Set<String> = [
    "horizon_seconds", "intentDigest", "intentRecordDigest", "intentLimit",
  ]
  static let fifteenTiming: Set<String> = [
    "slotMissed", "quoteMissing", "labelMissing", "marketCount", "frozenCount", "quotedCount",
    "issueLeftMs", "inferredCount", "quoteAttempts", "referenceBlocked", "pageFailures",
    "referenceFailures", "issueMs",
  ]
  static let fifteenPoints: Set<String> = [
    "modelBuild", "catalogDigest", "decisionUp", "decisionScore", "q05Bps", "q50Bps", "q95Bps",
    "decisionSource", "meanSource", "quantileSources", "issuedAt", "observationFreeze",
    "validUntil", "mode", "riskStatus",
  ]
  static let fifteenIntents: Set<String> = [
    "intentAction", "intentReason", "intentTargetBps", "intentStopLossBps", "intentTakeProfitBps",
    "committedAt", "reviewAt", "costCovered",
  ]
  static let fifteenLabels: Set<String> = ["actualUp", "actualBps"]
  static let fifteenFields = fifteenIdentity.union(fifteenTiming).union(fifteenPoints)
    .union(fifteenIntents).union(fifteenLabels)

  static func validFifteen(_ event: [String: Any], kind: String) -> Bool {
    func digest(_ field: String) -> Bool {
      guard let value = event[field] as? String else { return false }
      return value.range(of: #"\A[0-9a-f]{64}\z"#, options: .regularExpression) != nil
    }
    func number(_ field: String) -> Double? {
      guard let value = event[field] as? String, let n = Double(value), n.isFinite else { return nil }
      return n
    }
    let contract = event["experimentSha256"] as? String
    let keys = Set(event.keys)
    let hasBudget = !keys.isDisjoint(with: ["notionalPercent", "sizingSha256", "fullBudget"])
    guard event["horizon_seconds"] as? Int == 900, digest("modelDigest"),
      !keys.contains(where: { $0.hasPrefix("strategy") }), event["featureSha256"] == nil,
      event["requestedLimit"] == nil else { return false }
    if contract == DemoSessionStatus.fifteenContract {
      guard digest("intentDigest"), digest("intentRecordDigest"),
        let limit = event["intentLimit"] as? Int, (1...5).contains(limit) else { return false }
      if event["reviewSha256"] == nil && hasBudget { return false }
      if let review = event["reviewSha256"] {
        guard let value = review as? String, DemoSessionStatus.FifteenReview(rawValue: value) != nil
        else { return false }
      }
    } else {
      guard contract == legacyFifteenContract, !hasBudget, !keys.contains(where: { $0.hasPrefix("intent") }),
        event["reviewSha256"] == nil else { return false }
    }
    guard kind == "forecast" else {
      guard keys.isDisjoint(with: fifteenPoints), keys.isDisjoint(with: fifteenLabels),
        keys.isDisjoint(with: fifteenIntents), event["predictionKind"] == nil else { return false }
      for key in keys.intersection(fifteenTiming) {
        guard kind == "risk" else { return false }
        if key == "slotMissed" || key == "labelMissing" {
          guard event[key] as? Bool == true else { return false }
        } else if (event[key] as? Int ?? -1) < 0 { return false }
      }
      return true
    }
    guard keys.isDisjoint(with: fifteenTiming), digest("decisionId"),
      let symbol = event["instId"] as? String,
      symbol.range(of: #"\A[A-Z0-9]{1,40}-USDT-SWAP\z"#, options: .regularExpression) != nil,
      let start = event["targetStart"] as? Int, start > 0, start < 253_402_300_800_000,
      start % 900_000 == 0, event["targetEnd"] as? Int == start + 900_000,
      let prediction = event["predictionKind"] as? String else { return false }
    if prediction == "fifteen_minute_label" {
      guard keys.isDisjoint(with: fifteenPoints), keys.isDisjoint(with: fifteenIntents),
        let actual = number("actualBps"), let up = event["actualUp"] as? Bool,
        let available = event["availableAt"] as? Int else { return false }
      return available >= start + 900_000 && up == (actual > 0)
    }
    let native = symbol == "BTC-USDT-SWAP"
    if let build = event["modelBuild"] {
      guard let value = build as? String, value.range(of: #"\A[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}(?:-r[0-9]{1,4})?\z"#,
        options: .regularExpression) != nil else { return false }
    }
    for key in ["decisionSource", "meanSource", "quantileSources"] where event[key] != nil {
      guard let value = event[key] as? String else { return false }
      let sources = value.components(separatedBy: ",")
      let allowed: Set<String> = ["A", "B", "C", "D", "H-A-C4-W24", "H-B-LGB-cost-W24", "H-C-TCN-SSL-W24", "H-D-ATT"]
      guard (1...3).contains(sources.count), allowed.isSuperset(of: sources) else { return false }
    }
    guard keys.isDisjoint(with: fifteenLabels), digest("catalogDigest"),
      event["inputEnd"] as? Int == start - 60000, event["observationFreeze"] as? Int == start - 10000,
      let issued = event["issuedAt"] as? Int, let generated = event["generatedAt"] as? Int,
      issued >= start - 5000, issued <= generated, generated < start, event["availableAt"] as? Int == generated,
      let valid = event["validUntil"] as? Int, start < valid, valid <= start + 900_000,
      let score = number("decisionScore"), (0...1).contains(score), event["decisionUp"] is Bool, event["model"] as? String == DemoSessionStatus.fifteenName,
      event["mode"] as? String == (native ? "native" : "extrapolated"),
      event["riskStatus"] as? String == (native ? "native-demo" : "unvalidated-transfer"),
      let probability = number("probabilityUp"), (0...1).contains(probability),
      number("expectedReturnBps") != nil, event["referencePx"] is NSNull || (number("referencePx") ?? 0) > 0,
      let low = number("q05Bps"), let median = number("q50Bps"), let high = number("q95Bps"),
      low <= median, median <= high else { return false }
    if prediction == "fifteen_minute" { return keys.isDisjoint(with: fifteenIntents) }
    guard prediction == "strategy_intent", contract == DemoSessionStatus.fifteenContract,
      let reason = event["intentReason"] as? String,
      ["accepted","direction_or_cost","tail_risk","requires_vacancy"].contains(reason),
      let commit = event["committedAt"] as? Int, generated <= commit, commit < start,
      let review = event["reviewAt"] as? Int, start < review, review <= start + 24 * 900_000,
      let size = event["intentTargetBps"] as? Int, (-1000000...1000000).contains(size),
      let stop = event["intentStopLossBps"] as? Int, (1...60).contains(stop),
      let take = event["intentTakeProfitBps"] as? Int, (1...120).contains(take),
      (number("estimatedCostBps") ?? -1) >= 0, event["costCovered"] is Bool,
      let action = event["intentAction"] as? String,
      ["enter","hold","exit","skip"].contains(action), let side = event["side"] as? String,
      event["forecastKeySha256"] == nil || digest("forecastKeySha256")
    else { return false }
    let direction = size > 0 ? "long" : size < 0 ? "short" : "flat"
    return side == direction && ["enter", "hold"].contains(action) == (size != 0)
  }
}
