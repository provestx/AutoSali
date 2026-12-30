import Foundation

/// 只用于显示。保留小额非零值和缺失标记，不参与门槛或资金计算。
public enum DemoNumber {
  public static func formatted(_ value: Double?, digits: Int, signed: Bool = false) -> String {
    guard let value, value.isFinite, (0...12).contains(digits) else { return "待核实" }
    let magnitude = abs(value)
    let prefix = value < 0 ? "−" : (signed && value > 0 ? "+" : "")
    let unit = pow(10.0, -Double(digits))
    if magnitude > 0 && magnitude < unit {
      return prefix + String(format: "%.3g", magnitude)
    }
    return prefix + String(format: "%.*f", digits, magnitude)
  }

  public static func bps(_ raw: String?) -> String {
    formatted(raw.flatMap(Double.init), digits: 3, signed: true) + " bp"
  }

  public static func probability(_ raw: String?) -> String {
    guard let raw, let number = Double(raw), (0...1).contains(number) else { return "待核实" }
    return formatted(number * 100, digits: 2) + "%"
  }
}

extension DemoDeployment {
  /// 交易所时间，排除 23:45 UTC 跨日格。与确认时、更新中心共用同一边界。
  public static func nextTarget(at now: Int, offset: Int = 0) -> Int? {
    let (stamp, overflow) = now.addingReportingOverflow(offset)
    guard !overflow, (-29999...29999).contains(offset), stamp > 0, stamp < 253_402_299_000_000 else { return nil }
    let target = stamp - stamp % 900_000 + 900_000
    return target % 86_400_000 > 84_600_000 ? target + 900_000 : target
  }

  public static func lastTarget(before until: Int) -> Int? {
    guard until > 900_000, until < 253_402_300_800_000 else { return nil }
    let target = (until - 1) / 900_000 * 900_000
    return target % 86_400_000 > 84_600_000 ? target - 900_000 : target
  }
}

extension DemoSessionStatus.FifteenOutcome {
  /// 本次目标的计数只从该目标的落账摘要取得。不能借用下一轮正在滚动的清单和就绪数。
  public func heading(currentTarget: Int?) -> String {
    let scope = target == currentTarget ? "本格评估" : "最近评估"
    return scope + " · " + DemoSessionStatus.eventTime(target)
  }

  private func message(_ raw: String?) -> String? {
    guard let text = raw?.trimmingCharacters(in: .whitespacesAndNewlines),
      text.count <= 120,
      text.range(of: #"\A(?:[0-9]{1,4} 个合约)?(?:[\u4e00-\u9fff，。；、！？（）：“”·]| BTC 或 ETH )+\z"#,
        options: .regularExpression) != nil
    else { return nil }
    return text
  }

  public var missingForecast: String? {
    guard predicted == 0 else { return nil }
    if let cause = message(missedReason) { return cause }
    if marketCount == 0 { return "该目标没有候选合约。" }
    if frozenCount == 0 { return "该目标没有可用的冻结行情。" }
    if issueLeftMs == 0 { return "签发开始时，距该目标已无剩余时间。" }
    if inferredCount == 0 { return "推理未返回有效输出，具体原因未记录。" }
    return "该目标未产生有效预测，具体原因未记录。"
  }

  public var registrationWarning: String? {
    guard predicted > 0, registered == nil || (registered ?? 0) < predicted else { return nil }
    if let issue = message(registrationIssue) { return issue }
    if late == true { return nil }
    if let registered { return "尚有 \(predicted - registered) 个预测未登记意图，原因待核实。" }
    return nil
  }

  public var registrationSummary: String {
    let count = registered.map(String.init) ?? "未记录"
    return "有效预测 \(predicted) · 登记意图 \(count) · 入场复核 \(checked) · 拒绝 \(rejected)"
  }

  public var diagnostics: [String] {
    func value(_ field: Int?) -> String { field.map(String.init) ?? "未记录" }
    func ms(_ field: Int?) -> String { field.map { "\($0) ms" } ?? "未记录" }
    let market = "候选 \(value(marketCount)) · 冻结行情 \(value(frozenCount)) · 其中报价合格 \(value(quotedCount))"
    let issue = "报价刷新次数 \(value(quoteAttempts)) · 签发开始时剩余 \(ms(issueLeftMs))"
    let inference = "推理非空返回 \(value(inferredCount)) · 有效预测 \(predicted) · 签发耗时 \(ms(issueMs))"
    var lines = [market]
    if referenceFailures != nil || referenceBlocked != nil || pageFailures != nil {
      let references = "参考合约失败 \(value(referenceFailures)) · 受影响合约 \(value(referenceBlocked))"
      lines.append(references + " · 分页读取失败 \(value(pageFailures)) 个合约")
    }
    lines.append(issue)
    lines.append(predicted == 0 ? inference : inference + " · 落账耗时 " + ms(commitMs))
    return lines
  }
}

extension DemoSessionStatus {
  public var endLabel: String {
    if finishing == true || state == .finishing { return "收尾中" }
    if threeMinute == true { return "停止新增并立即收尾…" }
    return experiment == true ? "停止新增并等条件退出…" : "只读核对后结束…"
  }

  /// 两个来源取并集。账户核验失效时后台可隐藏组合，仍须显示已知风险。
  public var urgentSymbols: [String: String] {
    guard source == .official, state != .ended else { return [:] }
    var items = protectionAlerts ?? [:]
    for leg in portfolio?.items ?? [] {
      if let message = leg.protectionAlert {
        items[leg.instId] = message
      } else if !leg.covered && leg.receiptReserved != true &&
        account?.positions?.contains(where: { $0.instId == leg.instId }) == true && items[leg.instId] == nil {
        items[leg.instId] = "已有净仓，兜底保护尚未核实。请核对原单、余仓及有效止损。"
      }
    }
    return items
  }

  public var riskOrderedLegs: [Portfolio.Leg] {
    let urgent = urgentSymbols
    let isolated = Set(finishIsolated ?? [])
    func rank(_ leg: Portfolio.Leg) -> Int {
      if urgent[leg.instId] != nil { return 0 }
      if isolated.contains(leg.instId) { return 1 }
      return leg.covered ? 3 : 2
    }
    return (portfolio?.items ?? []).sorted { (rank($0), $0.instId) < (rank($1), $1.instId) }
  }

  /// 消息只由本机常量组成，不把后台正文、标的、账户、余额和原号写入系统通知。
  public var riskNotices: [String: String] {
    guard source == .official, state != .ended else { return [:] }
    var notes: [String: String] = [:]
    for symbol in urgentSymbols.keys {
      notes["protection-" + symbol] = "逐币保护或退出待核实，请立即查看「持仓与收尾」并核对模拟专户。"
    }
    if !(finishIsolated ?? []).isEmpty || resumeExits == true {
      notes["exit"] = "收尾尚未完成，请核对隔离合约、原委托和剩余仓位。"
    }
    if reviewRequired == true || permitsRetirement || permitsRecovery ||
        (fault?.faultRecovered == nil && fault?.critical(blocked: state == .blocked) == true) {
      notes["review"] = "模拟会话需要人工复核，请查看故障详情与原单状态。"
    }
    if let text = expiryNotice { notes["expiry"] = text }
    return notes
  }

  public var expiryNotice: String? {
    guard state != .ended, horizonSeconds == 900, let until = fifteenUntil,
      let now = observedAt ?? lastAccountAt else { return nil }
    let cutoff = min(until, intentPolicy?.rule.validUntilMs ?? until)
    guard cutoff > 900_000 else { return nil }
    // 四期限配对最后一格可以跨日。旧版单币时界仍单独核对。
    let target = pairManifest == nil ? DemoDeployment.lastTarget(before: cutoff)
      : (cutoff - 1) / 900_000 * 900_000
    guard let last = target else { return nil }
    if now >= last { return "本场模型或策略已无后续有效目标。核对原仓保护和收尾，新权重需另开场确认。" }
    if last - now <= 86_400_000 {
      return pairManifest == nil ? "本场模型或策略将在一天内用完有效目标。自动接续仅适用于观察与新场次。"
        : "本场配对模型或策略将在一天内用完有效目标，后继版本须手动选择并重新确认。"
    }
    return nil
  }

  public var fifteenHeadline: String {
    if state != .running { return title }
    if pairManifest != nil {
      guard let count = pairMature else { return "配对观测 · 等待核验" }
      if count < 96 { return "成熟观测 \(count) / 96 · 暂不新增" }
      if fifteenOutcome == nil { return "成熟观测 96 / 96 · 等待配对复评" }
    }
    if fifteenPreview == true { return "预览清单 · 等待下一采集时段" }
    let eligible = fifteenEligible ?? 0
    let ready = fifteenReady ?? 0
    let warm = fifteenWarm ?? ready
    if let result = fifteenOutcome, result.target == fifteenTarget {
      if result.predicted == 0 { return "本格未产生有效预测" }
      if result.registered == 0 && result.late != true { return "本格已有预测 · 未登记意图" }
      if result.late == true { return "本格迟到 · 不补发过期信号" }
      if (result.rechecking ?? 0) > 0 && (fifteenQueue ?? 0) > 0 { return "等待重新核价" }
      if result.predicted > 0 && result.entered == 0 { return "本格无开仓候选" }
      if result.entered > 0 && result.price == result.entered { return "价格偏离超限" }
      if result.checked > 0 && result.checked == result.rejected { return "入场复核未通过" }
      if (fifteenQueue ?? 0) > 0 { return "等待入场复核" }
      return "本格已评估 · 请核对回执"
    }
    if warmingFifteen == true && eligible > 0 {
      return warm < eligible ? "预热历史 · 已补齐 \(warm) / \(eligible)" : "历史已齐 · 等待末段收盘"
    }
    if ready > 0 { return "输入就绪 \(ready) / \(eligible) · 等待预测" }
    return (fifteenFailed ?? 0) > 0 ? "尚未核实 · 查看逐币原因" : "等待本格清单和行情"
  }
}

extension DemoSessionControls {
  public func exitBlocker(at now: Int) -> String? {
    guard let current = current(at: now) else { return "状态已过期，请刷新并只读复核原账户。" }
    guard current.resumeExits == true, !canPrepareExits(at: now) else { return nil }
    if let fault { return fault.guidance }
    if !current.verified || current.account == nil { return "原账户未核实，请先只读复核。" }
    if (current.horizonSeconds == 900 ? current.canFifteen : current.canThree) != true {
      return "后台暂未允许恢复收尾，请核对原委托、隔离原因与余仓。"
    }
    return "原场授权、回执或账户时效待核实。请刷新并核对原单，勿重复提交。"
  }
}
