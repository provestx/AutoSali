import Foundation

/// 本机后台的模拟盘专用状态。严禁从离线快照、行情连接或研究曲线推断账户状态。
public struct DemoSessionStatus: Decodable, Equatable, Sendable {
  public enum Phase: String, Decodable, Sendable {
    case idle, paused, running, blocked, ended, checking, starting, stopping, recovering
    case observing, finishing
    case researchOnly = "research_only"

    public var title: String {
      switch self {
      case .idle: return "未启动"
      case .checking: return "验证中"
      case .starting: return "启动中"
      case .recovering: return "对账中"
      case .researchOnly: return "运行中 · 历史研究"
      case .observing: return "运行中 · 仅观察"
      case .finishing: return "收尾中"
      case .stopping: return "暂停中"
      case .paused: return "已暂停"
      case .running: return "运行中"
      case .blocked: return "待核实"
      case .ended: return "已结束"
      }
    }
  }

  public static let modelName = "ProvMO 0.1"
  /// 仅绑定这一份模拟实验契约。历史清单、包摘要或模型名称均不能替代它。
  public static let experimentContract =
    "b4835bc5f08b8855868b263d948e78871d8294c3edcc3cdb2d6ce4aa8caeea28"

  public static func eventTime(_ ms: Int) -> String {
    let text = ShanghaiClock.event(ms)
    return text == "时间待核实" ? text : text + " 北京时间"
  }

  /// 与当前运行层独立核对同一份冻结包，不能仅凭显示名称选中其他副本。
  public static func accepts(_ card: ProvMO?) -> Bool {
    guard let card else { return false }
    return card.manifest.name == "ProvMO" && card.manifest.version == "0.1"
      && card.manifest.scope == "offline_history_only"
      && card.digest == "c0ea6557c02bf0d3df59c063fa5b51e6088e4b23ef7f6cd6923c452339fbd8c6"
  }
  public enum Source: String, Decodable, Sendable {
    case official = "okx_demo"
    case fixture, local

    public var title: String {
      switch self {
      case .official: return "欧易官方模拟盘"
      case .fixture: return "离线测试数据"
      case .local: return "本机状态"
      }
    }
  }

  public let source: Source
  public let state: Phase
  public let verified: Bool
  public let configured, canStart: Bool?
  public let verifiedAt, observedAt, lastAccountAt: Int?
  public let serverOffsetMs, clockUncertaintyMs, accountReadMs: Int?
  public let protectionAlerts: [String:String]?
  public let fifteenFirst, fifteenUntil: Int?

  private func freshAccount(at local: Int) -> Bool {
    let offset = serverOffsetMs ?? 0
    let (now, overflow) = local.addingReportingOverflow(offset)
    guard !overflow, (-29999...29999).contains(offset),
      let stamp = lastAccountAt, stamp > 0, stamp <= now else { return false }
    return now - stamp < 20_000
  }
  public let pending, hasPosition: Bool?
  public let sessionId, model: String?
  public let revision: String?
  public let orderAccess: Bool?
  public let startedAt: Int?
  public let finishing, canObserve: Bool?
  public let canExperiment, experiment: Bool?
  public let nextTargetAt: Int?
  public let assessment: Assessment?
  public enum FifteenReview: String, Sendable {
    case single = "5e0925546da313e0a32f8e45c6105332ce4101b1546972fd84c6b4d0bbca02a8"
    case hold = "e9938ab3c84b7de71f3734f24a54ae2aa7af02ec0ba3ed013e5945b921b9a28a"
    case dynamic = "8eb5c23c53e984ead84e7870cb364fbc898b6d42560ccd8b6d87727582bd199a"
    case strict = "3cd5543beee289f8c82706c96ed8dba7f7934286250ef8ce50127d74962710e9"

    public var summary: String {
      switch self {
      case .single: return "到期只减仓退出"
      case .hold: return "同向达标续持 · 最多十窗"
      case .dynamic: return "空席递补 · 同币重入核算成本 · 转弱最多缓冲两轮"
      case .strict: return "严格成本筛选 · 转弱最多缓冲两轮"
      }
    }
    public var terms: String {
      switch self {
      case .single, .hold: return summary
      case .dynamic: return DemoSessionStatus.dynamicTerms
      case .strict: return DemoSessionStatus.costTerms
      }
    }
  }
  public var fifteenReview: FifteenReview? { reviewSha256.flatMap(FifteenReview.init(rawValue:)) }
  public static let fifteenName = "ProvMO-15M"
  public static let fifteenContract = "5fa75cd99d14891188032a03fa8f89e641f057451eb777eca44c58ea5a15a210"
  public static let threeName = "ProvMO-3M 0.1.0"
  public static let parameterContract = "eb6bb38af35a8b6d4dda7ceba281b3839ec1c757dfa4d6e5e35332fcace956a6"
  public static let exitContract = "9afe5610fcb1997834f63daa9cc00e606f75d7ebe29672e676331c64ec295fe1"
  public static let fiveContract = "4c0ead74529f10bf2520c4628970688a1bd0201f18cc5c9c4e7e4e72ebc7deba"
  public static let multiContract = "0f07c6cb492185089ac337e3af1679eca76d7cf163355a3a7d751eb4e4e199bc"
  public static let catalogContract = "7870fe8da2fc7391f00600740d8840122ffeb4171b5cad2eea1e1a6eca8d574e"
  public let strategy: RunStrategy?
  public let fault: RunDiagnostic?
  public static let sizingContract = "769d4b2a8f32a63dcc8aa8a40c057349f01d72d530125be2eddaea7e3288829c"
  public static let publicContract = "352c32e0c171baf510a7e999fb60eb4b1c42724f7de99aa38b314643a4658388"
  public let featureSha256: String?
  public var featureSource: String { horizonSeconds == 900 || featureSha256 != nil ? "匿名公开行情" : "模拟行情" }
  public static let reviewContract = "47efb2cdd4f22ac95c3d7d443b6b07fb52c2e1b9704417eebe4f5355585032e9"
  public static let trialReview = "d3a19c2cb31e04d83ece3067ec8e091bd8b59f92c0978ac942d8675ad4716897"
  public static let dynamicReview = "034880c415fc37fa950060d6fc6351e57dc21aa6c1e8d91fcb2190810e2cdf44"
  public static let dynamicTerms = "动态换仓 · 核清空席后新币可按原方向规则试仓，预期可能未覆盖费用。同币须退出后的新预测覆盖成本，且改善超过成本或连续两窗同向达标。无退出预测时按新窗净增益核对。轻微转弱最多缓冲两轮，明显反向或保护失效退出，最多十窗。"
  public static let trialTerms = "探索试仓 · 空席按原方向规则试仓，预期可能未覆盖费用。本场平仓核清后同币冷却六分钟，原席六分钟内换币须新窗口且覆盖成本。正常结束且账户核清后，新场次不继承冷却。轻微转弱最多缓冲两轮，明显反向或保护失效退出，最多十窗。"
  public static let costTerms = "严格成本筛选 · 可能整场空仓。开仓须覆盖双边手续费、价差、每侧至少 1 基点滑点和 2 基点缓冲。原向概率 ≥48%、原向收益 ≥−2 基点且反手增益不足，最多缓冲两轮。反向概率 ≥52% 且收益反向、保护或行情不合格则退出。共限十窗，不直接反手。"
  public static let legacyReview = "4d51f33c2c6e032ed0dec2963536adc8ad14bf09384303d0ecaf1dd621aa2f3c"
  public let reviewSha256: String?
  public var rolling: Bool {
    state == .running && (horizonSeconds == 900 ? fifteenReview != .single : reviewSha256 != nil)
  }
  public let sizingSha256: String?
  public let recoveryChecks, readOnlyChecks, notionalPercent: Int?
  public let canRetire: Bool?
  public let retireIssue: String?
  public var permitsRetirement: Bool {
    canRetire == true && source == .official && configured == true && threeMinute == true
      && sessionId != nil && verified && orderAccess == false && state == .finishing
      && finishing == true && recoveryChecks == nil && (1...5).contains(finishRemaining?.count ?? 0)
  }
  public let canRecover: Bool?
  public var permitsRecovery: Bool {
    canRecover == true && source == .official && configured == true && threeMinute == true
      && sessionId != nil && !verified && reviewRequired != true && orderAccess == false
      && recoveryChecks == nil && (state == .blocked || state == .finishing)
  }
  public static let percentages = [0, 5, 10, 15, 20, 25]
  public let fullBudget: Bool?
  public static let cashContract = "2a05ff257a1139dbd8cc32ea0ea37339f8552cb4169a0ebd441c09b78557e9fe"
  public static let fullBudgetChoice = -1
  public static let choices = percentages + [fullBudgetChoice]
  public var budgetChoice: Int { fullBudget == true ? Self.fullBudgetChoice : (notionalPercent ?? 0) }
  public static let fullLimits = "按可用 USDT 均分，按名义额预留入场 10 和退出 30 基点。总名义限权益 100%，单币限 25%，入场各留 0.2% 波动余量。多空不抵扣，3 倍杠杆保证金最多约为权益的三分之一"
  public static func targetLabel(_ percent: Int) -> String {
    if percent == fullBudgetChoice { return "满仓探索 · 可用 USDT 保证金预算" }
    return percent == 0 ? "每币最小张数" : "目标总名义仓位为 USDT 权益的 \(percent)%"
  }
  public func targetSummary(_ percent: Int, slots: Int, targetBps: Int? = nil) -> String {
    let label = Self.targetLabel(percent)
    if percent == Self.fullBudgetChoice, slots > 0, let account,
      let equity = Double(account.equity), let free = Double(account.available) {
      let pool = portfolio?.cashPool.flatMap { Double($0) } ?? max(0, min(equity, free))
      let hardLimit = min(equity * 0.25, equity / Double(slots)) * 0.998
      let nominal = min(hardLimit, equity * Double(targetBps ?? 10000) / 10000)
      return label + String(format: " · 本席含费用预算 %.2f · 单币入场名义上限 %.2f USDT", pool / Double(slots), nominal)
    }
    guard percent > 0, slots > 0, let account, let equity = Double(account.equity), equity > 0 else { return label }
    let total = equity * Double(percent) / 100
    let seat = min(total / Double(slots), equity * Double(targetBps ?? 10000) / 10000)
    return label + String(format: " · 此刻 %.2f USDT · 每币最多 %.2f", total, seat)
  }
  public var utilization: String? {
    guard let book = portfolio, let account, let equity = Double(account.equity), equity > 0,
      let positions = account.positions, positions.count == book.items.count else { return nil }
    var total = 0.0
    for item in book.items {
      guard let raw = item.notional, let value = Double(raw) else { return nil }
      total += value
    }
    return String(format: "已核实持仓名义 %.2f USDT · 占权益 %.2f%%", total, total * 100 / equity)
  }
  public let inFlightCount, unknownCount: Int?
  public let reviewRequired: Bool?
  public let finishStep: String?
  public let finishRemaining, finishIsolated: [String]?
  public let finishCount, finishElapsedMs: Int?
  public let finishImmediate: Bool?
  public var finishSummary: String {
    guard let remaining = finishRemaining, let count = finishCount, let elapsed = finishElapsedMs
    else { return finishReason }
    let progress = "已核清 " + String(count - remaining.count) + "/" + String(count)
      + String(format: " 币 · 已用 %.1f 秒", Double(elapsed) / 1000)
    let pending = remaining.isEmpty ? "" : " · 待核 " + remaining.joined(separator: "、")
    let isolated = (finishIsolated ?? []).map { symbol in
      let code = portfolio?.items.first(where: { $0.instId == symbol })?.receiptDiagnostic?.faultCode
      return symbol + (code.map { " (" + $0 + ")" } ?? "")
    }
    let detail = isolated.isEmpty ? "" : " · 隔离 " + isolated.joined(separator: "、")
    return progress + pending + detail + "。 " + finishReason
  }
  private var finishReason: String {
    if let checks = recoveryChecks { return "账户只读复核 \(checks)/2，暂缓提交。" }
    if canRecover == true { return "账户复核超时，等待本人确认。" }
    if !verified && finishStep != "second" && finishStep != "recheck" {
      return "账户核验未通过，执行暂停，请核对故障详情。"
    }
    if resumeExits == true { return "本机执行已暂停，核对原仓后确认恢复收尾。仅减仓，不开新仓。" }
    switch finishStep {
    case "receipt": return "原委托回执待核对，不重发。"
    case "position": return "仍有余仓或账本持仓，核对保护、退出条件及实际成交。"
    case "orders": return "普通挂单尚未清零，等待对账。"
    case "stops": return "保护单或策略单仍在，等待对账。"
    case "second": return "首次只读核验通过，等待第二次核验。"
    case "recheck": return "等待连续两次只读复核，执行保持暂停。"
    case "manual": return "核验未通过，请重新验证原模拟账户。"
    default: return verified ? "正在核对专户和收尾账本。" : "请验证原模拟账户以继续只读收尾。"
    }
  }
  public static let oldExploreContract =
    "47871e2cb1b72b2e8651b728a51c51e5005fdabbe5b44379d98f0c81e6afae51"
  public static let exploreContract =
    "32bc116a0a3c3e585316404614f2886f0a605b59008f2bb2a2a220fa3e97fe92"
  public static let v2ExploreContract =
    "0d2ff71d3b3093271a6c6ac452ea2b62a906dcd28eaf981f04c1588340b06e78"
  public let resumeExits: Bool?
  public let portfolio: Portfolio?
  public struct Portfolio: Decodable, Equatable, Sendable {
    public let items: [Leg]
    public let limit: Int
    public let verified: Bool
    public let cashPool, cashPerSeat, cashRemaining, cashReserve, exitReserve, usedMargin: String?
    public var cashDetail: String? {
      guard let cashRemaining, let cashReserve, let exitReserve else { return nil }
      func money(_ raw: String?) -> String {
        guard let raw, let value = Double(raw), value.isFinite else { return "待核实" }
        if value > 0 && value < 0.0001 { return "<0.0001" }
        return String(format: value < 1 ? "%.4f" : "%.2f", value)
      }
      let costs = " · 费用与滑点预留 " + money(cashReserve) + "（含退出 " + money(exitReserve) + "）"
      return "已占保证金 " + money(usedMargin) + costs + " · 未分配预算 " + money(cashRemaining) + " USDT"
    }
    public let checkingReceipt, independentReview: Bool?
    public let budgetState, verificationIssue, grossExcess: String?
    public var urgentBudget: Bool {
      ["risk_cap", "gross_cap", "margin_cap", "available"].contains(budgetState ?? "")
    }
    public var budgetMessage: String? {
      guard verified else { return nil }
      let excess = Double(grossExcess ?? "") ?? 0
      let delta = excess > 0 && excess < 0.0001 ? "<0.0001" : String(format: "%.4f", excess)
      let above = "名义预占超出上限 " + delta + " USDT"
      switch budgetState {
      case "full": return "新增预算已满 · 保留原仓复评，额度恢复后自动复核"
      case "drift": return above + " · 在 0.5% 波动范围内，暂停新增，回落后自动复核"
      case "symbol_drift": return "单币名义预占轻微超限 · 暂停新增，回落后自动复核"
      case "risk_cap": return "常规或兜底损失预算超限 · 禁止新增，核对只减仓回执"
      case "gross_cap": return (excess > 0 ? above : "单币超出名义上限") + " · 超过维持线，核对只减仓回执"
      case "margin_cap": return "保证金预占超限 · 禁止新增，核对只减仓回执"
      case "available": return "可用资金未满足预留要求 · 禁止新增，请核对预算与余仓"
      default: return nil
      }
    }
    public var verificationMessage: String {
      switch verificationIssue {
      case "pending_order": return "原委托尚未核清 · 暂缓新增，按原编号核对回执"
      case "protection_count", "protection": return "原保护数量或内容不符 · 暂缓新增，请核对保护单"
      case "position_set", "position_size", "entry_price": return "持仓与账本不符 · 暂缓新增，请核对归属、张数与均价"
      case "open_orders": return "存在未核清挂单 · 暂缓新增，请核对原委托"
      case "leg_issue": return "单币归属或退出待核实 · 暂缓新增，请核对余仓和回执"
      case "seat_cap": return "持仓与席位配置不一致 · 暂缓新增"
      case "stop": return "已触及保护价 · 请核对只减仓回执"
      case "stale": return "持仓已到复评时点 · 请核对复评或退出进度"
      default: return "组合状态待核实 · 暂缓新增，请核对持仓、保护和委托"
      }
    }
    public let riskNormal, riskBackup, reservedMargin, gross, grossLimit, normalLimit, backupLimit: String
    fileprivate var valid: Bool {
      guard (1...5).contains(limit), items.count <= limit, Set(items.map(\.instId)).count == items.count,
        [cashPool, cashPerSeat, cashRemaining, cashReserve, exitReserve, usedMargin, grossExcess].compactMap({ $0 }).allSatisfy(Self.amount),
        [riskNormal, riskBackup, reservedMargin, gross, grossLimit, normalLimit, backupLimit].allSatisfy(Self.amount)
      else { return false }
      return items.allSatisfy { item in
        item.instId.range(of: #"\A[A-Z0-9]{1,40}-USDT-SWAP\z"#, options: .regularExpression) != nil
          && (item.leverage.map { (1...10).contains($0) } ?? true)
          && [item.plannedMargin, item.plannedNotional].compactMap({ $0 }).allSatisfy(Self.amount)
          && ["long","short"].contains(item.direction) && item.receipt != nil
          && item.exitAt > 0 && item.exitAt < 253_402_300_800_000
          && [item.normalPx, item.backupPx, item.reservedMargin, item.riskNormal, item.riskBackup,
              item.gross, item.quantity, item.filled, item.margin ?? "0", item.notional ?? "0", item.targetQty ?? "0", item.plannedQty ?? "0"].allSatisfy(Self.amount)
          && (Double(item.filled) ?? -1) <= (Double(item.quantity) ?? -1)
      }
    }
    private static func amount(_ v: String) -> Bool {
      v.range(of: #"\A[0-9]{1,70}(?:\.[0-9]{1,32})?\z"#, options: .regularExpression) != nil
    }
    public struct Leg: Decodable, Equatable, Identifiable, Sendable {
      public let instId, direction, normalPx, backupPx, reservedMargin, riskNormal, riskBackup, gross: String
      public let report, quantity, filled: String
      public let extensions, firstOpenedAt, reviewedAt: Int?
      public let exitAt: Int
      public let covered, reducing: Bool
      public let receiptReserved: Bool?
      public let protectionAlert: String?
      public let receiptDiagnostic: RunDiagnostic?
      public var receiptProgress: String? {
        guard let note = receiptDiagnostic, note.valid, note.faultStage == "receipt" else { return nil }
        let scope = receiptReserved == true ? "本币风险按原单全额预占" : "等待核对实仓及保护"
        return instId + " · " + note.summary + " · 第 " + String(note.faultCount) + " 次 · " + scope + " · 按原号自动复核"
      }
      public let sizeCaps: [String:String]?
      public var capsSummary: String? {
        guard let sizeCaps else { return nil }
        return sizeCaps.keys.sorted().compactMap { key -> String? in
          guard let title = DemoSessionStatus.sizeReasons[key], let raw = sizeCaps[key],
            Double(raw)?.isFinite == true else { return nil }
          return title + " " + raw
        }.joined(separator: " · ")
      }
      public let targetQty, plannedQty, sizeReason: String?
      public let plannedMargin, plannedNotional: String?
      public let leverage: Int?
      public var sizing: String? {
        guard let targetQty, let plannedQty, let sizeReason,
          let cause = DemoSessionStatus.sizeReasons[sizeReason] else { return nil }
        if let leverage, let plannedMargin, let plannedNotional,
          let margin = Double(plannedMargin), let value = Double(plannedNotional) {
          let plan = String(format: " · 计划名义 %.2f · 保证金 %.2f USDT", value, margin)
          return "\(leverage) 倍 · 目标 \(targetQty) 张 · 计划 \(plannedQty) 张" + plan + " · " + cause
        }
        return "开仓目标 \(targetQty) 张 · 计划 \(plannedQty) 张 · \(cause)"
      }
      public let margin, notional: String?
      public var id: String { instId }
      public var receipt: String? {
        let names = ["intent":"已登记", "accepted":"已受理", "filled":"已成交", "live":"挂单中",
          "partially_filled":"部分成交", "unknown":"结果未知", "rejected":"拒绝",
          "canceled":"已撤余单", "mmp_canceled":"保护撤单"]
        guard let name = names[report] else { return nil }
        let prefix = reducing ? "只减仓" : "开仓"
        let progress = ["intent","accepted","unknown","rejected"].contains(report)
          ? "委托 \(quantity) 张" : "成交 \(filled)/\(quantity) 张"
        return "\(prefix) · \(name) · \(progress)"
      }
    }
  }
  static let sizeReasons = ["budget":"目标预算","exposure":"单币或组合名义上限","depth":"入场限价内深度","exitDepth":"退出侧深度","tier":"风险档位",
    "exchange":"交易所上限","available":"可用资金与预留","margin":"保证金限额","risk":"止损与风险预算","lot":"按步长取整"]
  public let threeScan: MarketScan?
  public let publicFilters: [String:String]?
  public var publicDetails: [String] {
    let labels = ["public_face":"面值不符", "public_missing":"无同名合资格永续", "public_history":"上市未满 31 分钟"]
    guard let filters = publicFilters else { return [] }
    return labels.keys.sorted().compactMap { code in
      let names = filters.filter { $0.value == code }.keys.sorted().map { $0.replacingOccurrences(of:"-USDT-SWAP",with:"") }
      return names.isEmpty ? nil : (labels[code] ?? "") + " · " + names.joined(separator:"、")
    }
  }
  public struct MarketScan: Decodable, Equatable, Sendable {
    public let scanAt, scanTotal, scanUnsupported, scanEligible, scanVisited: Int
    public let scanPredicted, scanRemaining, scanRefused, scanQuoteExcluded, scanReused: Int
    public let scanDone, scanPublicExcluded: Int?
    public let scanGaps: [String: Int]?
    private static let categories = ["public_expired":"公开清单过期","spec":"两端合约规格不符","zero_volume":"31 分钟窗口含零量分钟", "incomplete":"31 分钟输入不足或未确认",
      "bar_anchor":"分钟锚点不符", "bar_rollover":"跨分钟过期", "bar_skew":"时差超限", "unconfirmed":"分钟线未确认",
      "discontinuous":"时间缺口", "clock":"时钟或迟到", "transport":"连接中断",
      "rate_limit":"限频", "invalid":"输入异常"]
    public var gapSummary: String? {
      guard let scanGaps, !scanGaps.isEmpty else { return nil }
      return scanGaps.keys.sorted().map { (Self.categories[$0] ?? "未分类") + " " + String(scanGaps[$0] ?? 0) }
        .joined(separator: " · ")
    }
    public var gaps: Int { scanVisited - scanPredicted - scanReused }
    public var excluded: Int { scanTotal - scanEligible - scanQuoteExcluded - (scanPublicExcluded ?? 0) }
    public var progress: String {
      let suffix = scanDone == nil ? "待扫描" : "未覆盖"
      return "已扫描 \(scanVisited)/\(scanEligible)  ·  有效预测 \(scanPredicted)  ·  \(suffix) \(scanRemaining)"
    }
    public var summary: String {
      "发现 \(scanTotal)  ·  规格或资格排除 \(excluded)  ·  公开规格筛除 \(scanPublicExcluded ?? 0)  ·  报价或深度排除 \(scanQuoteExcluded)  ·  缺数 \(gaps)  ·  去重 \(scanReused)  ·  复核未过 \(scanRefused)"
    }
    fileprivate var valid: Bool {
      guard scanAt > 0, scanAt < 253_402_300_800_000,
        [scanTotal, scanUnsupported, scanEligible, scanVisited, scanPredicted, scanRemaining,
         scanRefused, scanQuoteExcluded, scanReused, scanPublicExcluded ?? 0].allSatisfy({ (0...100_000).contains($0) })
      else { return false }
      if let scanGaps {
        guard Set(Self.categories.keys).isSuperset(of: scanGaps.keys),
          scanGaps.values.allSatisfy({ (1...100_000).contains($0) }),
          scanGaps.values.reduce(0, +) == gaps else { return false }
      }
      return scanEligible == scanVisited + scanRemaining && gaps >= 0
        && scanUnsupported <= excluded && scanRefused <= scanPredicted
        && (scanDone ?? scanAt) >= scanAt
    }
  }
  private let orders: [Report]?
  private struct Report: Decodable, Equatable, Sendable {
    let instId, state, side, sz, accFillSz, entryCheck: String?
    let reduceOnly: Bool?
    let at: Int?
  }
  public var recentOrder: String? {
    guard let order = orders?.first, let symbol = order.instId, let stamp = order.at,
      symbol.range(of: #"\A[A-Z0-9]{1,40}-USDT-SWAP\z"#, options: .regularExpression) != nil,
      let qty = order.accFillSz, let size = order.sz,
      [qty, size].allSatisfy({ $0.range(of: #"\A[0-9]{1,32}(?:\.[0-9]{1,32})?\z"#, options: .regularExpression) != nil })
    else { return nil }
    let action = order.reduceOnly == true ? "只减仓" : (order.side == "buy" ? "做多" : "做空")
    let states = ["intent": "已登记", "accepted": "已受理", "filled": "已成交", "live": "挂单中",
                  "canceled": "已撤余单", "mmp_canceled": "保护撤单", "partially_filled": "部分成交",
                  "unknown": "结果未知", "rejected": "已拒绝"]
    if order.state == "rejected", let code = order.entryCheck,
      let message = RunDiagnostic.entryChecks[code] {
      return "最近意图 " + Self.beijingTime(stamp) + " · " + symbol + " · 未发送 · " + message
    }
    let result = states[order.state ?? ""] ?? "待核实"
    let filled = ["filled","partially_filled","canceled","mmp_canceled"].contains(order.state ?? "")
      ? " · 累计成交 \(qty)/\(size) 张" : " · 委托 \(size) 张"
    return "最近委托 " + Self.beijingTime(stamp) + " · " + symbol + " " + action + " · " + result + filled
  }
  public let threeContract: String?
  public let canThree, threeMinute: Bool?
  public let canFifteen, warmingFifteen: Bool?
  public let horizonSeconds, nextFifteenAt: Int?
  public let fifteenDigest: String?
  public let moduleChoice: ModuleChoice?
  public let pairVersion, pairManifest: String?
  public let pairMature, pairHistory, pairRequired: Int?
  public let pairHistorical: Bool?
  public let pairPool, pairReady: Int?
  public let pairStage, pairSkippedReason: String?
  public let pairSkippedTarget: Int?
  public let pairRecordedAt, pairIssuedAt, pairCurrentFeesReady: Int?
  public let pairHistoryPool, pairHistoryReady, pairFeesReady, pairCachedMinutes, pairTailReady: Int?
  public let pairValuation, pairWarmKnown: Bool?
  public struct RoundSummary: Decodable, Equatable, Sendable {
    public let targetMs, mature, history, historyUsed: Int
    public let valuation, issued: Bool
  }
  public let pairLastRound: RoundSummary?
  public let pairScreenTarget, pairDecisionTarget, pairHistoryTarget: Int?
  public let pairScreenCounts: [String: Int]?
  public let pairDecisionReason: String?
  public struct RegisteredSignal: Decodable, Equatable, Sendable, Identifiable {
    public let instId, side, decisionId: String
    public let targetStart: Int
    public var id: String { decisionId }
  }
  private let pairSignals: [RegisteredSignal]?

  // 只展示同一轮、方向相反的两份计划，缺失时不从历史预测或持仓推算。
  public var registeredSignals: [RegisteredSignal] {
    guard componentVersion(pairVersion) != nil, let rows = pairSignals, rows.count == 2,
      rows[0].targetStart > 0, rows[0].targetStart == rows[1].targetStart,
      rows[0].instId != rows[1].instId, rows[0].id != rows[1].id,
      Set(rows.map(\.side)) == ["long", "short"],
      rows.allSatisfy({
        validHex($0.id, count: 32)
          && $0.instId.range(of: #"\A[A-Z0-9]{1,32}-USDT-SWAP\z"#, options: .regularExpression) != nil
      }) else { return [] }
    return rows
  }

  /// 旧场只计实际收到的成熟观测。已授权的历史模式缺少计数时不推断进度。
  public var pairName: String? {
    guard let version = pairVersion, componentVersion(version) != nil else { return nil }
    return "ProvMO " + version
  }

  public var pairWarmCount: Int? {
    guard pairWarmKnown != false, let live = pairMature, (0...96).contains(live) else { return nil }
    guard pairHistorical == true else { return live }
    guard let history = pairHistory, (0...(96 - live)).contains(history) else { return nil }
    return live + history
  }
  public var frozenPair: PairPlan? {
    guard let version = pairVersion, let manifest = pairManifest, let policy = intentPolicy else { return nil }
    return PairPlan(version: version, manifest: manifest,
      strategy: policy.rule.id + " " + policy.rule.version, seats: policy.capacity, module: moduleChoice, bps: policy.rule.targetBps ?? 400)
  }
  public let intentPolicy: RunStrategy?
  public struct FifteenOutcome: Decodable, Equatable, Sendable {
    public let target, predicted, entered, signal, tail, unverified, other, checked, price, rejected: Int
    public let rechecking, registered, issueMs, commitMs: Int?
    public let missedReason, registrationIssue: String?
    public let marketCount, frozenCount, quotedCount, inferredCount, quoteAttempts, issueLeftMs: Int?
    public let referenceBlocked, pageFailures, referenceFailures: Int?
    public let longCount, shortCount, longTransfer, shortTransfer, standby, coveredSignals: Int?
    public let late: Bool?
    public let lastSymbol: String?
    var valid: Bool {
      let counters = [marketCount, frozenCount, quotedCount, inferredCount, quoteAttempts, referenceBlocked, pageFailures,
        referenceFailures, issueLeftMs, issueMs, commitMs, registered]
      // 预测可在报价缺失时单独落账。意图落账迟到时已有分类，实际登记数仍为零。
      guard counters.compactMap({ $0 }).allSatisfy({ $0 >= 0 }), (registered ?? 0) <= predicted else { return false }
      return target > 0 && target % 900000 == 0
        && [predicted, entered, signal, tail, unverified, other, checked, price, rejected, rechecking ?? 0].allSatisfy { (0...4096).contains($0) }
        && entered + signal + tail + unverified + other <= predicted
        && price <= entered && rejected <= checked && (rechecking ?? 0) <= price
        && (lastSymbol == nil || lastSymbol?.range(of: #"\A[A-Z0-9]{1,32}-USDT-SWAP\z"#, options: .regularExpression) != nil)
    }
  }
  public struct Resident: Decodable, Equatable, Sendable {
    public let digest: String?
    public let phase: String
    public let target, eligible, warm, ready: Int?
    public let latest: Batch?
    public struct Batch: Decodable, Equatable, Sendable {
      public let target, count: Int
      public let rows: [Point]
      public struct Point: Decodable, Equatable, Identifiable, Sendable {
        public let instId, mode, probability, mean: String
        public let up: Bool
        public let issued, received: Int
        public var id: String { instId }
      }
    }
    public var message: String {
      switch phase {
      case "loading": return "正在预热行情"
      case "session": return "会话优先"
      case "expired": return "权重已过期"
      case "invalid": return "行情、时钟或权重待核验"
      case "complete": return "观察完成"
      default: return "等待下一时点"
      }
    }
    var valid: Bool {
      guard ["loading", "waiting", "complete", "session", "expired", "invalid"].contains(phase),
        [eligible, warm, ready].compactMap({ $0 }).allSatisfy({ (0...4096).contains($0) }),
        (warm ?? 0) <= (eligible ?? 0), (ready ?? 0) <= (eligible ?? 0),
        digest == nil || digest?.range(of: #"\A[a-f0-9]{64}\z"#, options: .regularExpression) != nil
      else { return false }
      guard let latest else { return true }
      return latest.target >= 900000 && latest.count >= 0 && latest.count <= 4096
        && (latest.rows.count == latest.count || latest.rows.count == min(latest.count, 256))
        && Set(latest.rows.map(\.instId)).count == latest.rows.count
        && latest.rows.allSatisfy { p in
          guard let prob = Double(p.probability), let mean = Double(p.mean) else { return false }
          return (0...1).contains(prob) && abs(mean) <= 10000
            && p.instId.range(of: #"\A[A-Z0-9]{1,32}-USDT-SWAP\z"#, options: .regularExpression) != nil
            && p.mode == (p.instId == "BTC-USDT-SWAP" ? "native" : "extrapolated")
            && p.issued >= latest.target - 5000 && p.issued <= p.received && p.received < latest.target
        }
    }
  }
  public let resident: Resident?
  public let fifteenOutcome: FifteenOutcome?
  public let fifteenQueue, fifteenTarget, fifteenPagesRemaining, fifteenCacheHits, fifteenRefetched: Int?
  public let fifteenDueCount, fifteenBudgetMs, fifteenCacheInvalid, fifteenFetched: Int?
  public let fifteenScanned, fifteenEligible, fifteenReady, fifteenPredicted, fifteenSkipped: Int?
  public let fifteenScannedAt, fifteenLoaded, fifteenFailed: Int?
  public let fifteenPreview: Bool?
  public let fifteenWarm, fifteenReused, fifteenDeferred: Int?
  public let fifteenRows: [FifteenRow]?
  public struct FifteenRow: Decodable, Equatable, Identifiable, Sendable {
    public let instId, phase: String
    public let warm, deferred, decisionUp: Bool?
    public let firstReadyAt: Int?
    public let mode, reason, decisionId, estimatedCostBps, intentReason: String?
    public let decisionScore, q05Bps, q50Bps, q95Bps: Double?
    public let side, action, probabilityUp, expectedReturnBps: String?
    public var id: String { instId }
    public var label: String {
      if deferred == true { return "下轮续读" }
      if warm == true { return "等待末段" }
      switch action {
      case "enter": return side == "long" ? "做多候选" : "做空候选"
      case "exit": return "退出"
      case "hold": return "续持"
      case "skip": return "观望"
      default: return ["queued":"待回读", "loading":"预热中", "gap":"未核实", "ready":"输入就绪"][phase] ?? "待核实"
      }
    }
  }
  public let fifteenPoint: FifteenPoint?
  public let fifteenLabel: FifteenLabel?
  public struct FifteenPoint: Decodable, Equatable, Sendable {
    public let targetStart, targetEnd, generatedAt, committedAt: Int
    public let probabilityUp, expectedReturnBps, side, instId, modelDigest: String
    public let mode, riskStatus: String?
    public let decisionUp, costCovered: Bool
    public let q05Bps, q50Bps, q95Bps: Double
    public let quantileSources: [String]
  }
  public struct FifteenLabel: Decodable, Equatable, Sendable {
    public let instId: String?
    public let targetStart, targetEnd, availableAt: Int
    public let actualBps: Double
  }
  public let threePoints: [ThreePoint]?
  public let scanRows: [ThreePoint]?
  public let scanQueued, scanWaiting: [String]?
  public let nextThreeAt: Int?
  public struct ThreePoint: Decodable, Equatable, Sendable, Identifiable {
    public let instId: String
    public let assessedAt, nextAt: Int
    public let generatedAt, receivedAt, targetStart, targetEnd: Int?
    public let side, probabilityUp, expectedReturnBps: String?
    public let reused: Bool?
    public let featureSha256: String?
    public let gapReason, sizeReason, plannedQty, entryCheck: String?
    public let zeroMinutes, lastZeroAt: Int?
    public let modelDomain, reason: String?
    public var explanation: String? {
      if let entryCheck, let message = RunDiagnostic.entryChecks[entryCheck] {
        return "未发送 · " + message
      }
      if gapReason == "zero_volume", let zeroMinutes, (1...31).contains(zeroMinutes),
        let lastZeroAt, lastZeroAt > 0, lastZeroAt <= assessedAt {
        let source = featureSha256 == nil ? "模拟行情" : "匿名公开行情"
        return source + " vol · 31 分钟内 \(zeroMinutes) 根零量 · 最近北京 " + DemoSessionStatus.beijingTime(lastZeroAt)
      }
      if let sizeReason, let plannedQty, Double(plannedQty) != nil,
         let cause = DemoSessionStatus.sizeReasons[sizeReason] {
        return "计划 \(plannedQty) 张 · \(cause) · 成交以回执为准"
      }
      let generated = generatedAt.map { "生成 " + DemoSessionStatus.beijingTime($0) } ?? ""
      let end = targetEnd.map { " · 目标截止 " + DemoSessionStatus.beijingTime($0) + " · " } ?? ""
      let prefix = generated + end
      if reused == true { return prefix + "沿用有效预测，不重复执行。" }
      guard let reason, reason.range(of: #"\A[\u4e00-\u9fff，。；、！？（）：“”·]{1,80}\z"#, options: .regularExpression) != nil
        else { return nil }
      return prefix + reason
    }
    public var id: String { instId }
    public var signal: String {
      guard let probabilityUp, let p = Double(probabilityUp), let expectedReturnBps,
        let b = Double(expectedReturnBps) else { return "分钟线未齐或时钟异常 · 本轮跳过" }
      let goal = side == "long" ? "做多" : side == "short" ? "做空" : "空仓"
      let use = modelDomain == "unverified_extrapolation" ? "未验证外推" : "原域"
      return "上涨 " + DemoNumber.formatted(p * 100, digits: 2) + "% · 预计 "
        + DemoNumber.formatted(b, digits: 3, signed: true) + " bp · " + use + " " + goal
    }
  }

  func permitsThree(at now: Int, fifteen: Bool = false) -> Bool {
    guard threeContract == Self.exploreContract, (fifteen ? canFifteen : canThree) == true,
      startedAt == nil || (horizonSeconds == 900) == fifteen, verified, configured == true,
      source == .official, environment == "demo", orderAccess == false,
      state == .paused || (state == .finishing && resumeExits == true),
      revision != nil, sessionId != nil, finishing != true || resumeExits == true, experiment != true,
      startedAt == nil || threeMinute == true, account?.source == .official,
      freshAccount(at: now),
      problem == nil else { return false }
    if resumeExits == true {
      return threeMinute == true && portfolio?.items.isEmpty == false
    }
    return pending == false && hasPosition == false && account?.positions?.isEmpty == true
      && account?.openOrders == 0 && account?.stops == 0 && portfolio?.items.isEmpty != false
  }

  public static func beijingTime(_ ms: Int) -> String { ShanghaiClock.compact(ms) }

  public struct Assessment: Decodable, Equatable, Sendable {
    public let assessedAt, nextAt, horizonMs, cadenceMs, barMs, inputCount: Int
    public let status, model: String
    public let markPx, probabilityUp: String?
    public let generatedAt, targetStart, targetEnd, inputEndExclusive, markAt: Int?
    public let reused: Bool?
    let trainingEligible: Bool

    public var signal: String? {
      guard let probabilityUp, let p = Double(probabilityUp), (0...1).contains(p) else { return nil }
      let side = p > 0.5 ? "偏多" : p < 0.5 ? "偏空" : "中性"
      return side + " · 24 小时上涨概率 " + String(format: "%.2f%%", p * 100)
    }

    public var explanation: String {
      switch status {
      case "shadow": return "滚动预测仅供观察，不触发委托，不计入正式训练。"
      case "daily_ready": return "日频预测已记录，入场时仍须核对盘口和风控。"
      case "daily_skip": return "没有可执行的日频计划，不补单。"
      case "daily_wait": return "日频输入尚未核实，等待完整数据。"
      case "holding": return "已有仓位或挂单，继续核对保护和退出条件。"
      case "pending": return "原委托正在核对，不重复提交。"
      case "no_funds": return "模拟账户无可用资金，不新增。"
      default: return "本轮行情、时钟或模型输入未核实，不采用旧信号。"
      }
    }
  }
  private let contract, experimentStatus: String?

  public var runExportID: String? {
    source == .official && (startedAt ?? 0) > 0 ? sessionId : nil
  }

  public var matchesExperiment: Bool {
    contract == Self.experimentContract && environment == "demo" && source == .official
      && orderAccess == false
  }

  public var experimentMessage: String? {
    guard let experimentStatus, !experimentStatus.isEmpty else { return nil }
    if pairVersion != nil, experimentStatus.range(
      of: #"\A[\u4e00-\u9fff0-9 ，。；、！？（）：“”·/…]{1,120}\z"#, options: .regularExpression
    ) != nil { return experimentStatus }
    if let outcome = fifteenOutcome,
      experimentStatus == outcome.missingForecast || experimentStatus == outcome.registrationWarning {
      return experimentStatus
    }
    guard
      experimentStatus.range(
        of: #"\A[\u4e00-\u9fff，。；、！？（）：“”·]{1,80}\z"#, options: .regularExpression
      ) != nil
    else { return "实验提示未核实，请查看模拟盘观察记录。" }
    return experimentStatus
  }

  func permitsExperiment(at now: Int) -> Bool {
    guard matchesExperiment, canExperiment == true, configured == true, verified,
      revision != nil, sessionId != nil, state == .paused, finishing != true,
      startedAt == nil || experiment == true,
      pending == false, hasPosition == false, account?.source == .official,
      account?.positions?.isEmpty == true, account?.openOrders == 0, account?.stops == 0,
      freshAccount(at: now)
    else { return false }
    return problem == nil
  }
  public struct Position: Decodable, Equatable, Sendable, Identifiable {
    public let instId, pos, upl: String
    public let currentNet, sessionNet, fee, fundingFee, currentGross, exitEstimate: String?
    public let uTime: Int?
    public let origin, notionalUsd: String?
    public let exitImpactEstimate, stressExitNet, unrealized: String?
    public var ownership: String {
      switch origin {
      case "restored": return "原场次余仓"
      case "session": return "本场策略"
      case "unclaimed": return "未认领 · 仅观察"
      default: return "来源待核实"
      }
    }
    public var id: String { instId }
  }
  public struct Point: Decodable, Equatable, Sendable, Identifiable {
    public let at: Int
    public let equity: String
    public var id: Int { at }
    public var date: Date { Date(timeIntervalSince1970: Double(at) / 1000) }
  }
  public struct Change: Decodable, Equatable, Sendable {
    public let amount, percent: String
    public let since: Int
  }
  public struct Bills: Decodable, Equatable, Sendable {
    public let source: Source
    public let transfers, tradingFees, funding: String
    public let through: Int
  }
  public let series: [Point]?
  public let change: Change?
  public let bills: Bills?
  public struct Currency: Decodable, Equatable, Sendable, Identifiable {
    public let ccy: String
    public let cashBal, eq, availBal, eqUsd: String?
    public var id: String { ccy }
  }
  public struct Assets: Decodable, Equatable, Sendable {
    public let totalEq, notionalUsd: String?
    public let currencies: [Currency]
  }
  public struct Balance: Decodable, Equatable, Sendable {
    public let reductionsPerHour: String?
    public let netRealized, unrealized, sessionNet, exitEstimate, exitImpactEstimate, stressExitNet: String?
    public let attributionGap, reconciliationIssue: String?
    public let billsThrough, projectionVersion, balanceAt: Int?
    public let predictedLong, predictedShort, predictedFlat, openedLong, openedShort, closedOrders, fillCount, costSkipped: Int?
    public var distribution: String? {
      guard let predictedLong, let predictedShort, let predictedFlat, let openedLong, let openedShort, let closedOrders, let costSkipped else { return nil }
      let rate = reductionsPerHour.flatMap(Double.init).map { String(format: "（%.1f 单/小时）", $0) } ?? ""
      return "本场预测  多 \(predictedLong)  空 \(predictedShort)  空仓 \(predictedFlat)   ·   成交开仓  多 \(openedLong)  空 \(openedShort)   ·   成交减仓 \(closedOrders) 单\(rate)   ·   成本筛除 \(costSkipped)"
    }
    public let assetOverview: Assets?
    public let source: Source
    public let equity, available, upl: String
    public let openOrders, stops: Int
    public let positions: [Position]?
  }
  public let account: Balance?
  public struct Protection: Decodable, Equatable, Sendable {
    public let verified: Bool
    public let at: Int
  }
  public let protection: Protection?
  private let kind, code, environment, reason: String?
  private struct Decision: Decodable, Equatable, Sendable {
    let result, reason, predictionKind, dataSource, side: String?
    let generatedAt: Int?
    let probabilityUp: String?
  }
  private let decisions: [Decision]?
  private var latestPrediction: Decision? {
    guard experiment == true else {
      return decisions?.first {
        ($0.predictionKind == "historical_replay" && $0.dataSource == "provmo_holdout24")
          || ($0.predictionKind == nil && $0.dataSource == nil)
      }
    }
    guard matchesExperiment else { return nil }
    return decisions?.first {
      $0.predictionKind == "prospective" && $0.dataSource == "okx_public_history_candles_1H"
    }
  }
  public var modelAt: Int? { latestPrediction?.generatedAt }
  public var probability: String? { latestPrediction?.probabilityUp }
  public var signalDirection: String? {
    guard experiment == true else { return nil }
    switch latestPrediction?.side {
    case "buy": return "做多"
    case "sell": return "做空"
    case "hold": return "观望"
    default: return nil
    }
  }
  public var currentExperimentMessage: String? {
    guard verified, matchesExperiment, experiment == true, state == .running,
      !unresolved, problem == nil
    else { return nil }
    return experimentMessage
  }

  /// 运行层把未获执行许可的研究会话投影为 blocked。不能用已经过期的研究原因盖住新故障。
  public var researchOnly: Bool {
    if state == .researchOnly { return true }
    return state == .blocked && reason != nil && decisions?.first?.result == "research_only"
      && reason == decisions?.first?.reason && !unresolved
  }

  public var title: String {
    if permitsRecovery { return finishing == true ? "收尾待复核" : "原会话待复核" }
    if fault?.interruptedRead == true && !verified {
      if recoveryChecks != nil || readOnlyChecks != nil { return (fault?.readStatus ?? "连接波动") + " · 正在只读复核" }
      if reviewRequired != true { return "连接暂不可用 · 等待核实" }
    }
    if recoveryChecks != nil { return finishing == true ? "收尾中 · 正在只读复核" : "正在只读复核 · 暂缓提交" }
    if horizonSeconds == 900 && state == .running { return verified ? "运行中 · 15 分钟模拟交易" : "15 分钟状态待核实" }
    if threeMinute == true && state == .running { return verified ? "运行中 · 3M 模拟探索" : "3M 状态待核实" }
    if experiment == true && state == .running {
      return matchesExperiment && verified ? "运行中 · 官方模拟实验" : "实验状态待核实"
    }
    if researchOnly { return Phase.researchOnly.title }
    if state == .paused && verified && startedAt == nil { return "已验证 · 等待启动" }
    return state.title
  }

  public var problem: DemoSessionFault? {
    guard kind?.isEmpty == false || (code?.isEmpty == false && code != "0") else { return nil }
    return DemoSessionFault(kind: kind, code: code)
  }

  public var unresolved: Bool { pending == true || hasPosition == true }
  public var processing: Bool { [.checking, .starting, .stopping, .recovering].contains(state) }

  public var canEdit: Bool {
    guard source != .fixture, configured != nil, !unresolved, finishing != true else {
      return false
    }
    return (sessionId == nil && [.idle, .paused, .blocked].contains(state)) || state == .ended
  }

  public var canPause: Bool {
    source != .fixture
      && (researchOnly || [.observing, .running, .starting, .recovering].contains(state)
        || (state == .finishing && finishImmediate == true && resumeExits != true))
  }

  public var canEnd: Bool {
    source == .official && sessionId != nil && !processing && state != .ended && state != .finishing
      && finishing != true && resumeExits != true && (orderAccess == false || (!unresolved && verified))
  }

  public var canVerify: Bool {
    source != .fixture && configured == true && !processing && !canPause && recoveryChecks == nil && canRecover != true
      && (state != .finishing || !verified)
  }

  public func checked() throws -> Self {
    guard resident?.valid != false, fifteenOutcome?.valid != false,
      fifteenOutcome == nil || horizonSeconds == 900 else { throw ClientError.mismatch }
    func amount(_ value: String) -> Bool {
      value.range(of: #"\A-?[0-9]{1,70}(?:\.[0-9]{1,32})?\z"#, options: .regularExpression) != nil
    }
    if let protectionAlerts {
      guard protectionAlerts.count <= 5, protectionAlerts.allSatisfy({ symbol, issue in
        symbol.range(of: #"\A[A-Z0-9]{1,40}-USDT-SWAP\z"#, options: .regularExpression) != nil
          && !issue.isEmpty && issue.utf8.count <= 1024
      }) else { throw ClientError.mismatch }
    }
    if let remaining = finishRemaining {
      guard let count = finishCount, (0...5).contains(count), remaining.count <= count,
        let elapsed = finishElapsedMs, elapsed >= 0, Set(remaining).count == remaining.count,
        remaining.allSatisfy({ $0.range(of: #"\A[A-Z0-9]{1,40}-USDT-SWAP\z"#, options: .regularExpression) != nil }),
        let isolated = finishIsolated, isolated.count <= remaining.count, Set(isolated).isSubset(of: Set(remaining))
      else { throw ClientError.mismatch }
    }
    if fault?.valid == false || strategy?.valid == false || (strategy != nil && threeMinute != true) { throw ClientError.mismatch }
    if let portfolio {
      guard portfolio.limit == (horizonSeconds == 900 ? intentPolicy?.capacity ?? 1 : strategy?.capacity ?? 3), threeMinute == true, portfolio.valid, account != nil else { throw ClientError.mismatch }
    }
    if let featureSha256, threeMinute != true || featureSha256 != Self.publicContract { throw ClientError.mismatch }
    if let reviewSha256 {
      let allowed = horizonSeconds == 900 ? fifteenReview != nil :
        [Self.dynamicReview, Self.trialReview, Self.reviewContract, Self.legacyReview].contains(reviewSha256)
      guard threeMinute == true, allowed,
        portfolio?.items.allSatisfy({ (0...9).contains($0.extensions ?? 0) }) != false
      else { throw ClientError.mismatch }
    }
    if fullBudget == true && (threeMinute != true || notionalPercent != 0 || sizingSha256 != Self.cashContract) { throw ClientError.mismatch }
    if fullBudget != true && sizingSha256 == Self.cashContract { throw ClientError.mismatch }
    if let notionalPercent, !Self.percentages.contains(notionalPercent) { throw ClientError.mismatch }
    if (notionalPercent ?? 0) > 0 && (threeMinute != true || sizingSha256 != Self.sizingContract) { throw ClientError.mismatch }
    if let readOnlyChecks, verified || recoveryChecks != nil || !(0...1).contains(readOnlyChecks) { throw ClientError.mismatch }
    if let recoveryChecks, (threeMinute != true || verified || !(0...1).contains(recoveryChecks)) { throw ClientError.mismatch }
    if resumeExits == true && portfolio?.items.isEmpty != false { throw ClientError.mismatch }
    if let intentPolicy {
      guard horizonSeconds == 900, intentPolicy.valid, intentPolicy.rule.intent,
        intentPolicy.rule.horizons?.contains(900) == true else { throw ClientError.mismatch }
    }
    if moduleChoice != nil || pairVersion != nil || pairManifest != nil || pairMature != nil || pairRequired != nil
      || pairHistory != nil || pairHistorical == true {
      guard let plan = frozenPair, plan.valid, horizonSeconds == 900, fifteenReview == .strict,
        pairManifest == fifteenDigest, budgetChoice == (plan.module?.cash == true ? Self.fullBudgetChoice : plan.seats * 5),
        moduleChoice == nil || moduleChoice?.policy == intentPolicy?.digest,
        pairRequired == nil || pairRequired == 96,
        pairMature.map({ (0...96).contains($0) }) != false,
        pairHistory.map({ (0...96).contains($0) }) != false,
        (pairMature ?? 0) + (pairHistory ?? 0) <= 96,
        pairHistorical == true || (pairHistory ?? 0) == 0
      else { throw ClientError.mismatch }
    }
    if horizonSeconds != nil {
      guard horizonSeconds == 900, model == Self.fifteenName, strategy == nil, threeMinute == true,
        // 旧版账户读故障会留下空面板。接受空容器，拒绝跨周期内容与时间。
        featureSha256 == nil, canThree != true, threeScan == nil, nextThreeAt == nil,
        threePoints?.isEmpty != false, scanRows?.isEmpty != false,
        scanQueued?.isEmpty != false, scanWaiting?.isEmpty != false, publicFilters?.isEmpty != false,
        (fifteenReview == nil ? budgetChoice == 0 && sizingSha256 == nil : intentPolicy != nil),
        fifteenDigest?.range(of: #"\A[a-f0-9]{64}\z"#, options: .regularExpression) != nil
      else { throw ClientError.mismatch }
      if let rows = fifteenRows {
        guard let count = fifteenScanned, let eligible = fifteenEligible, eligible <= count,
          count >= 0, eligible >= 0, rows.count <= min(4096, eligible), Set(rows.map(\.instId)).count == rows.count,
          [fifteenLoaded, fifteenReady, fifteenFailed, fifteenPredicted, fifteenWarm, fifteenReused, fifteenDeferred]
            .compactMap({ $0 }).allSatisfy({ (0...eligible).contains($0) }),
          (fifteenWarm ?? 0) <= (fifteenLoaded ?? eligible),
          (fifteenReused ?? 0) <= (fifteenLoaded ?? eligible),
          (fifteenDeferred ?? 0) <= eligible - (fifteenWarm ?? 0),
          fifteenPreview != true || (rows.isEmpty && eligible == 0)
        else { throw ClientError.mismatch }
        for row in rows {
          guard row.instId.range(of: #"\A[A-Z0-9]{1,32}-USDT-SWAP\z"#, options: .regularExpression) != nil,
            row.warm != true || (row.phase == "loading" && row.deferred != true),
            row.deferred != true || ["loading", "queued"].contains(row.phase),
            ["ready", "gap", "loading", "queued"].contains(row.phase) else { throw ClientError.mismatch }
          if let id = row.decisionId, id.range(of: #"\A[a-zA-Z0-9_-]{1,64}\z"#, options: .regularExpression) == nil {
            throw ClientError.mismatch
          }
          if let action = row.action {
            guard row.phase == "ready", ["enter", "hold", "exit", "skip"].contains(action),
              let side = row.side, (["hold", "enter"].contains(action) ? ["long", "short"].contains(side) : side == "flat"),
              let probability = row.probabilityUp, let prob = Double(probability), 0 < prob, prob < 1,
              let expected = row.expectedReturnBps, let mean = Double(expected), abs(mean) <= 10000
            else { throw ClientError.mismatch }
          } else if row.probabilityUp != nil || row.expectedReturnBps != nil || row.side != nil { throw ClientError.mismatch }
        }
      }
      if let x = fifteenPoint {
        let native = x.instId == "BTC-USDT-SWAP"
        let route = (native && x.mode == "native" && x.riskStatus == "native-demo")
          || (!native && x.mode == "extrapolated" && x.riskStatus == "unvalidated-transfer"
            && intentPolicy?.rule.allowExtrapolation == true)
        guard x.instId.range(of: #"\A[A-Z0-9]{1,32}-USDT-SWAP\z"#, options: .regularExpression) != nil,
          (intentPolicy == nil ? native : route), x.targetStart > 60_000, x.targetStart < 253_402_300_800_000,
          x.modelDigest == fifteenDigest, x.targetStart % 900000 == 0, x.targetEnd == x.targetStart + 900000,
          x.generatedAt >= x.targetStart - 5000, x.committedAt >= x.generatedAt, x.committedAt < x.targetStart,
          x.q05Bps <= x.q50Bps, x.q50Bps <= x.q95Bps else { throw ClientError.mismatch }
      }
    }
    if threeMinute == true {
      guard threeContract == Self.exploreContract, model == (horizonSeconds == 900 ? Self.fifteenName : Self.threeName), experiment != true,
        assessment == nil, canExperiment != true, environment == "demo", source != .local,
        orderAccess == false else { throw ClientError.mismatch }
      if let scan = threeScan {
        guard scan.valid, nextThreeAt == scan.scanAt + 180_000 else { throw ClientError.mismatch }
      }
      let queued = scanQueued ?? []
      let waiting = scanWaiting ?? []
      guard (threePoints?.count ?? 0) <= max(3, strategy?.capacity ?? 3),
        (scanRows?.count ?? 0) <= min(256, threeScan?.scanVisited ?? 0),
        queued.count <= min(256, threeScan?.scanRemaining ?? 0), waiting.count <= 5,
        Set(queued + waiting).count == queued.count + waiting.count,
        Set(queued).isDisjoint(with: (scanRows ?? []).map(\.instId)),
        (queued + waiting).allSatisfy({
          $0.range(of: #"\A[A-Z0-9]{1,40}-USDT-SWAP\z"#, options: .regularExpression) != nil
        }) else { throw ClientError.mismatch }
      for points in [threePoints ?? [], scanRows ?? []] where !points.isEmpty {
        guard Set(points.map(\.instId)).count == points.count else { throw ClientError.mismatch }
        for item in points {
          let original = ["BTC-USDT-SWAP", "ETH-USDT-SWAP"].contains(item.instId)
          guard item.instId.range(of: #"\A[A-Z0-9]{1,40}-USDT-SWAP\z"#, options: .regularExpression) != nil,
            original ? (item.modelDomain ?? "original") == "original" : item.modelDomain == "unverified_extrapolation",
            item.assessedAt > 0, item.assessedAt < 253_402_300_800_000,
            item.nextAt == item.assessedAt + 180_000,
            let nextThreeAt, item.assessedAt >= (threeScan?.scanAt ?? item.assessedAt), item.assessedAt < nextThreeAt
          else { throw ClientError.mismatch }
          if let value = item.probabilityUp {
            guard amount(value), (0...1).contains(Double(value) ?? -1),
              let expected = item.expectedReturnBps, amount(expected),
              let side = item.side, ["long", "short", "flat"].contains(side),
              let t = item.targetStart, t > 0, t < 253_402_300_800_000, t % 60_000 == 0,
              item.targetEnd == t + 180_000, let received = item.receivedAt, let generated = item.generatedAt,
              t <= item.assessedAt, item.assessedAt < t + (item.reused == true ? 180_000 : 60_000),
              t <= received, received <= generated, generated < t + 60_000
            else { throw ClientError.mismatch }
          } else if item.side != nil || item.generatedAt != nil { throw ClientError.mismatch }
        }
      }
    } else if threeScan != nil || threePoints != nil || nextThreeAt != nil
      || scanRows != nil || scanQueued != nil || scanWaiting != nil { throw ClientError.mismatch }
    if let point = assessment {
      guard experiment == true, point.model == Self.modelName,
        point.cadenceMs == 180_000, point.horizonMs == 86_400_000,
        point.barMs == 3_600_000, point.inputCount == 25, !point.trainingEligible,
        point.assessedAt > 0, point.assessedAt < 253_402_300_800_000,
        point.nextAt == point.assessedAt + point.cadenceMs,
        point.markPx.map({ amount($0) && (Double($0) ?? 0) > 0 }) ?? true
      else { throw ClientError.mismatch }
      if let probability = point.probabilityUp {
        guard amount(probability), point.signal != nil, let t = point.targetStart,
          let end = point.targetEnd, let generated = point.generatedAt,
          t > 3_600_000, t < 253_402_300_800_000, t % point.barMs == 0,
          end == t + point.horizonMs, point.inputEndExclusive == t - point.barMs,
          generated >= t - point.barMs, generated < t,
          ["shadow", "daily_ready", "daily_skip", "no_funds"].contains(point.status)
        else { throw ClientError.mismatch }
      }
    }
    if let account {
      guard verified, source != .local, account.source == source, (lastAccountAt ?? 0) > 0,
        account.openOrders >= 0, account.stops >= 0,
        [account.equity, account.available, account.upl].allSatisfy(amount),
        [account.netRealized, account.unrealized, account.sessionNet, account.exitEstimate,
          account.exitImpactEstimate, account.stressExitNet, account.attributionGap].compactMap({ $0 }).allSatisfy(amount)
      else { throw ClientError.mismatch }
      if let assets = account.assetOverview {
        let ids = assets.currencies.map { $0.ccy.uppercased() }
        guard assets.totalEq.map(amount) ?? true, assets.notionalUsd.map(amount) ?? true, ids.contains("USDT"), Set(ids).count == ids.count
        else { throw ClientError.mismatch }
        for item in assets.currencies {
          guard item.ccy.range(of: #"\A[A-Za-z0-9]{1,40}\z"#, options: .regularExpression) != nil,
            [item.cashBal, item.eq, item.availBal, item.eqUsd].compactMap({ $0 }).allSatisfy(amount)
          else { throw ClientError.mismatch }
        }
      }
      if let positions = account.positions {
        guard Set(positions.map(\.id)).count == positions.count,
          positions.allSatisfy({
            $0.instId.range(of: #"\A[A-Z0-9]+-USDT-SWAP\z"#, options: .regularExpression) != nil
              && [$0.currentNet, $0.sessionNet, $0.fee, $0.fundingFee, $0.currentGross, $0.exitEstimate, $0.exitImpactEstimate, $0.stressExitNet, $0.unrealized].compactMap({ $0 }).allSatisfy(amount)
              && amount($0.pos) && amount($0.upl) && ($0.notionalUsd.map(amount) ?? true)
          })
        else { throw ClientError.mismatch }
      }
    }
    if let series, !series.isEmpty {
      guard series.count <= 240, series.last?.at == lastAccountAt,
        series.last?.equity == account?.equity,
        zip(series, series.dropFirst()).allSatisfy({ $0.at < $1.at }),
        series.allSatisfy({ $0.at > 0 && amount($0.equity) })
      else { throw ClientError.mismatch }
    }
    if let change {
      guard account != nil, let startedAt, startedAt > 0, startedAt <= change.since,
        change.since < (lastAccountAt ?? 0), amount(change.amount), amount(change.percent)
      else { throw ClientError.mismatch }
    }
    if let bills {
      guard change != nil, bills.source == source, bills.through > 0,
        [bills.transfers, bills.tradingFees, bills.funding].allSatisfy(amount)
      else { throw ClientError.mismatch }
    }
    guard
      probability.map({ amount($0) && (0...1).contains(Double($0) ?? -1) }) ?? true,
      canObserve != true
        || (verified && source == .official && account != nil && sessionId != nil && !processing
          && finishing != true),
      orderAccess != true,
      revision.map({ $0.range(of: #"\A[a-f0-9]{32}\z"#, options: .regularExpression) != nil })
        ?? true,
      environment == nil || environment == "demo",
      !verified || (configured != false && (verifiedAt ?? 0) > 0),
      canStart != true || (verified && [.paused, .idle, .ended].contains(state)),
      ![.running, .researchOnly].contains(state) || (configured != false && sessionId != nil),
      sessionId.map({
        $0.range(of: #"\A[a-zA-Z0-9_-]{1,64}\z"#, options: .regularExpression) != nil
      }) ?? true,
      model == nil || model == Self.modelName || (threeMinute == true && model == (horizonSeconds == 900 ? Self.fifteenName : Self.threeName)) || (source == .fixture && model == "测试夹具")
    else { throw ClientError.mismatch }
    return self
  }
}

/// 错误仅取已知类别或欧易代码，不回显后台正文、请求头、账户标识或系统路径。
public enum DemoSessionFault: Error, Sendable, Equatable {
  case environment, clock, passphrase, network, permissions, identity, auth, keychain, model, threeModel
  case intentExpired, intentPeriod, intentSeats, intentChanged, pairMissing, pairUnavailable
  case conflict, unknown, missing, limited, timeout, balanceData
  case accountUID, accountType, accountMode, positionMode, autoLoan, copyRole
  case assetCurrency, assetTime, assetDebt, assetBusy, assetUnverified
  case usdtMissing, usdtEquity, usdtAvailable

  public init(kind: String?, code: String?) {
    switch code {
    case "50101": self = .environment
    case "50102", "50112", "50036": self = .clock
    case "50105": self = .passphrase
    case "50110", "50121": self = .network
    case "50111", "50113", "50114", "50119": self = .auth
    case "50120", "50123", "50030": self = .permissions
    case "50011", "50061": self = .limited
    case "50004": self = .timeout
    default:
      switch kind {
      case "environment": self = .environment
      case "clock": self = .clock
      case "permission": self = .permissions
      case "account", "identity": self = .identity
      case "balance": self = .balanceData
      case "account_uid": self = .accountUID
      case "account_type": self = .accountType
      case "account_mode": self = .accountMode
      case "position_mode": self = .positionMode
      case "auto_loan": self = .autoLoan
      case "copy_role": self = .copyRole
      case "asset_currency": self = .assetCurrency
      case "asset_time", "time_account_invalid", "time_account_ahead", "time_account_future", "time_usdt_invalid", "time_usdt_ahead", "time_usdt_future", "time_other_invalid", "time_other_ahead", "time_other_future": self = .assetTime
      case "asset_debt": self = .assetDebt
      case "asset_busy": self = .assetBusy
      case "asset_unverified": self = .assetUnverified
      case "usdt_missing": self = .usdtMissing
      case "usdt_equity": self = .usdtEquity
      case "usdt_available": self = .usdtAvailable
      case "authentication", "auth": self = .auth
      case "ip", "network": self = .network
      case "keychain": self = .keychain
      case "missing": self = .missing
      case "rate_limit": self = .limited
      case "timeout": self = .timeout
      case "intent_expired": self = .intentExpired
      case "intent_period": self = .intentPeriod
      case "intent_seats": self = .intentSeats
      case "intent_changed": self = .intentChanged
      case "pair_missing": self = .pairMissing
      case "pair_unavailable": self = .pairUnavailable
      case "three_model": self = .threeModel
      case "model": self = .model
      case "conflict": self = .conflict
      default: self = .unknown
      }
    }
  }

  public var guidance: String {
    switch self {
    case .missing: return "尚无可用凭据。请设置独立的欧易模拟交易 API。"
    case .limited: return "欧易暂时限频。请稍后刷新核对，不要重复提交操作。"
    case .timeout: return "欧易应答超时，结果待核实。请核对会话状态与模拟盘回执，勿重复提交。"
    case .environment: return "环境不匹配。请从欧易「模拟交易」重新创建专户 API，连接不会切换到实盘。"
    case .clock: return "未取得可信的欧易时间或签名时间被拒。请查看校时诊断，网络恢复后重新验证。"
    case .passphrase: return "口令不符。请核对创建这组模拟 API 时设置的 Passphrase。"
    case .network: return "连接受限。请检查网络和模拟 API 的 IP 白名单，再验证连接。"
    case .permissions: return "权限不符。请只授予模拟 API 读取和交易权限，关闭提币。"
    case .identity: return "模拟账户身份未核实。请核对原账户与未决记录，使用同一组模拟 API 重新验证。"
    case .balanceData: return "模拟账户余额响应不完整。请刷新模拟盘资产后重新验证。"
    case .accountUID: return "模拟账户 UID 不匹配或缺失。请核对同一组模拟凭据。首次配置普通账户可留空 UID。"
    case .accountType: return "未核实普通模拟账户身份。请确认 API 来自本人模拟交易页面，无需创建子账户。"
    case .accountMode: return "未核实合约模式。请在欧易模拟交易的「交易设置 → 账户模式」核对是否为合约模式。"
    case .positionMode: return "未核实单向持仓。请在欧易模拟交易的合约设置中核对持仓模式。本版不支持双向持仓。"
    case .autoLoan: return "未确认自动借币已关闭。请在欧易模拟账户核对借币设置。"
    case .copyRole: return "未核实普通交易角色。请核对模拟账户是否正在带单或跟单。"
    case .assetCurrency: return "余额明细缺少币种或有重复记录。请稍后重新验证，不必移除闲置虚拟币。"
    case .assetTime: return "余额更新时间缺失或晚于欧易校准时间。请稍后复核。"
    case .assetDebt: return "检测到负债、利息或负余额。请在模拟账户资产明细中核对借款和利息。"
    case .assetBusy: return "其他币种有冻结、占用或持仓风险。请在模拟盘核对挂单、仓位和策略。闲置虚拟币可保留。"
    case .assetUnverified: return "余额明细不足以核实占用。请刷新模拟盘资产后重新验证。无需卖出闲置虚拟币。"
    case .usdtMissing: return "余额明细中没有 USDT。请核对模拟交易账户中的虚拟 USDT 余额。"
    case .usdtEquity: return "未核实正数 USDT 权益。请查看模拟账户的 USDT 币种权益，其他虚拟币不计入。"
    case .usdtAvailable: return "USDT 可用余额缺失或异常。请在模拟交易账户核对 USDT 可用金额后重新验证。"
    case .auth: return "认证未通过。请将同一组模拟 API 的三项凭据重新填入，并核对有效期。"
    case .keychain: return "无法访问本机钥匙串。请解锁登录钥匙串，并核对 AutoSali 的访问权限。"
    case .intentExpired: return "部署和策略的共同有效期未覆盖下一目标，请检查更新。原仓仍可收尾。"
    case .intentPeriod: return "策略未声明当前预测时效，请选择支持相应周期的策略。"
    case .intentSeats: return "席位超过已签名的策略或模型范围，请重新核对本场上限。"
    case .pairMissing: return "请在更新中心安装并验证 ProvMO。"
    case .pairUnavailable: return "无法验证模型，已暂停开仓。请在更新中心重新检查。"
    case .intentChanged: return "模型、策略或席位与确认不符。恢复原场须核对原摘要。"
    case .threeModel: return "无法验证原会话的模型，请检查本机安装。"
    case .model: return "模型尚未核实。请在 ProvMO 页面检查本机版本与完整性。"
    case .conflict: return "会话状态已变化。请刷新并核对现有会话、委托和持仓。"
    case .unknown: return "结果待核实。请刷新会话并在「模拟盘观察」核对委托和持仓，勿重复提交。"
    }
  }
}

/// 新场从核验过的本机安装项选择，原场只读取冻结的版本和席位。
public struct PairPlan: Sendable, Equatable {
  public let version, manifest, strategy: String
  public let seats: Int
  public var module: ModuleChoice? = nil
  public var bps: Int = 400
  public var minimum: Int { module?.directional == true ? 1 : 2 }
  var valid: Bool {
    componentVersion(version) != nil && validHex(manifest, count: 64) && (minimum...5).contains(seats)
      && module?.valid != false && (1...400).contains(bps)
      && (module?.bounded == nil || (seats <= (module?.bounded?.limit ?? 1) && module?.bounded?.targetBps == bps))
  }
  public var budget: String {
    if let bounded = module?.bounded { return bounded.summary(seats: seats) }
    if let offer = module?.explore { return "满仓探索 · " + offer.summary }
    let cap = String(format: "%.2f", Double(bps) / 100)
    if module?.cash == true { return "满仓探索仅用模拟专户可用 USDT 分配保证金，每币名义上限为权益的 \(cap)%。" }
    return "每个仓位的目标价值不超过账户权益的 \(cap)%，总预算不超过权益的 \(seats * 5)%（\(seats) 席 × 5%）。"
  }
  public static let warmup = "启动后会用公开历史行情和实时数据补足 96 个周期。历史信号不会触发委托。"
}

public enum DemoSessionRequest: Sendable {
  case configure(DemoSessionInput)
  case fifteen(String, finish: Bool)
  case pair(PairPlan, finish: Bool, historical: Bool = false)
  case planned(String, RunStrategy, DemoSessionStatus.FifteenReview?, Int)
  case catalog(RunStrategy)
  case configuredThree(RunStrategy?, Int, Bool, Bool, Bool, Bool, previousTrial: Bool)
  case sized(RunStrategy?, Int)
  case verify, recover, retire, delete, start, monitor, experiment, three, pause, end, finishNow, resumeNow

  func encode(revision: String? = nil) throws -> Data {
    struct Body: Encodable {
      let op: String
      var uid, key, secret, passphrase, model: String?
      var confirmed: Bool?
      var revision, contract, modelDigest: String?
      var strategyId, strategyVersion, strategySha256, strategyProtocol: String?
      var sizingSha256, reviewSha256, featureSha256: String?
      var strategyLimit, notionalPercent: Int?
      var fullBudget, finishNow: Bool?
      var version, manifest: String?
      var seats: Int?
      var historical: Bool?
      var moduleChoice: ModuleChoice?
    }
    var body: Body
    var request = self
    var target: Int?
    var cost = false
    var strict = false
    var previousTrial = false
    var renew = false
    var usePublic = false
    if case .configuredThree(let strategy, let percent, let hold, let market, let aware, let filter, let previous) = self {
      previousTrial = previous
      strict = filter
      cost = aware
      guard DemoSessionStatus.choices.contains(percent) else { throw ClientError.mismatch }
      renew = hold
      usePublic = market
      if percent != 0 { target = percent }
      request = strategy.map { .catalog($0) } ?? .three
    } else if case .sized(let strategy, let percent) = self {
      guard percent != 0, DemoSessionStatus.choices.contains(percent) else { throw ClientError.mismatch }
      target = percent
      request = strategy.map { .catalog($0) } ?? .three
    }
    switch request {
    case .sized, .configuredThree: throw ClientError.mismatch
    case .configure(let input):
      guard input.issue == nil else { throw ClientError.mismatch }
      body = Body(
        op: "demoConfigure", uid: input.uid, key: input.key, secret: input.secret,
        passphrase: input.passphrase, confirmed: true)
    case .verify: body = Body(op: "demoVerify")
    case .retire:
      guard let revision, revision.range(of: #"\A[a-f0-9]{32}\z"#, options: .regularExpression) != nil else { throw ClientError.mismatch }
      body = Body(op: "demoRetire", confirmed: true)
    case .recover:
      guard let revision, revision.range(of: #"\A[a-f0-9]{32}\z"#, options: .regularExpression) != nil else { throw ClientError.mismatch }
      body = Body(op:"demoRecover", confirmed:true)
    case .delete: body = Body(op: "demoDelete", confirmed: true)
    case .start: body = Body(op: "demoStart", model: DemoSessionStatus.modelName, confirmed: true)
    case .monitor: body = Body(op: "demoMonitor", confirmed: true)
    case .catalog(let pick):
      guard !pick.rule.intent, pick.valid, let revision, revision.range(of: #"\A[a-f0-9]{32}\z"#, options:.regularExpression) != nil
      else { throw ClientError.mismatch }
      body = Body(op:"demoThree",model:DemoSessionStatus.threeName,confirmed:true,
        contract:pick.rule.parameters ? DemoSessionStatus.parameterContract : pick.rule.exits ? DemoSessionStatus.exitContract : pick.rule.five ? DemoSessionStatus.fiveContract : pick.rule.multi ? DemoSessionStatus.multiContract : DemoSessionStatus.catalogContract,
        strategyId:pick.rule.id,strategyVersion:pick.rule.version,strategySha256:pick.digest,
        strategyProtocol:pick.rule.parameters ? pick.rule.schema : nil, strategyLimit:pick.limit)
    case .planned(let digest, let pick, let review, let percent):
      guard let revision, validHex(revision, count: 32), validHex(digest, count: 64),
        pick.valid, pick.rule.intent, pick.rule.horizons?.contains(900) == true,
        DemoSessionStatus.choices.contains(percent), review != nil || percent == 0
      else { throw ClientError.mismatch }
      if percent != 0 { target = percent }
      body = Body(op: "demoFifteen", model: DemoSessionStatus.fifteenName, confirmed: true,
        contract: DemoSessionStatus.fifteenContract, modelDigest: digest, strategySha256: pick.digest,
        reviewSha256: review?.rawValue, strategyLimit: pick.limit)
    case .pair(let plan, let finish, let historical):
      guard let revision, validHex(revision, count: 32), plan.valid, !finish || !historical
      else { throw ClientError.mismatch }
      body = Body(op: "demoPair", confirmed: true, finishNow: finish ? true : nil,
        version: plan.version, manifest: plan.manifest, seats: plan.seats,
        historical: historical ? true : nil, moduleChoice: plan.module)
    case .fifteen(let digest, let finish):
      guard let revision, revision.range(of: #"\A[a-f0-9]{32}\z"#, options: .regularExpression) != nil,
        digest.range(of: #"\A[a-f0-9]{64}\z"#, options: .regularExpression) != nil
      else { throw ClientError.mismatch }
      body = Body(op: "demoFifteen", model: DemoSessionStatus.fifteenName, confirmed: true,
        contract: DemoSessionStatus.fifteenContract, modelDigest: digest, finishNow: finish ? true : nil)
    case .three:
      guard let revision, revision.range(of: #"\A[a-f0-9]{32}\z"#, options: .regularExpression) != nil
      else { throw ClientError.mismatch }
      body = Body(op: "demoThree", model: DemoSessionStatus.threeName, confirmed: true,
        contract: DemoSessionStatus.exploreContract)
    case .experiment:
      guard let revision,
        revision.range(of: #"\A[a-f0-9]{32}\z"#, options: .regularExpression) != nil
      else { throw ClientError.mismatch }
      body = Body(
        op: "demoExperiment", model: DemoSessionStatus.modelName, confirmed: true,
        contract: DemoSessionStatus.experimentContract)
    case .pause: body = Body(op: "demoPause")
    case .end: body = Body(op: "demoEnd", confirmed: true)
    case .finishNow, .resumeNow:
      guard let revision, revision.range(of: #"\A[a-f0-9]{32}\z"#, options: .regularExpression) != nil
      else { throw ClientError.mismatch }
      if case .resumeNow = request {
        body = Body(op: "demoThree", model: DemoSessionStatus.threeName, confirmed: true,
          contract: DemoSessionStatus.exploreContract, finishNow: true)
      } else {
        body = Body(op: "demoEnd", confirmed: true, finishNow: true)
      }
    }
    if target == DemoSessionStatus.fullBudgetChoice {
      body.fullBudget = true
      body.sizingSha256 = DemoSessionStatus.cashContract
      target = nil
    } else if target != nil { body.sizingSha256 = DemoSessionStatus.sizingContract }
    if usePublic { body.featureSha256 = DemoSessionStatus.publicContract }
    if renew {
      let trial = previousTrial ? DemoSessionStatus.trialReview : DemoSessionStatus.dynamicReview
      let aware = strict ? DemoSessionStatus.reviewContract : trial
      body.reviewSha256 = cost ? aware : DemoSessionStatus.legacyReview
    }
    body.notionalPercent = target
    if body.op != "demoPause" { body.revision = revision }
    var data = try JSONEncoder().encode(body)
    guard data.count < 8192 else { throw ClientError.oversized }
    data.append(10)
    return data
  }

  func send(revision: String? = nil, _ exchange: @escaping @Sendable (Data) throws -> Data)
    async throws
  {
    struct Envelope: Decodable {
      let ok: Bool
      let kind, code: String?
    }
    try await Task.detached(priority: .userInitiated) {
      var request = try self.encode(revision: revision)
      defer { request.resetBytes(in: 0..<request.count) }
      let result = try JSONDecoder().decode(Envelope.self, from: exchange(request))
      guard result.ok else { throw DemoSessionFault(kind: result.kind, code: result.code) }
    }.value
  }
}

/// 只在本轮本机快照有效且用户主动选择冻结模型时开放启动。后台仍须再次核验。
public struct DemoSessionControls: Sendable {
  public enum Action: String, Identifiable, Sendable {
    case start, monitor, experiment, three, recover, retire, end, delete
    public var id: Self { self }
  }

  public struct Confirmation: Identifiable, Sendable {
    public let id = UUID()
    public let action: Action
    fileprivate let at: Int
    fileprivate let status: DemoSessionStatus
    public func remainingSeconds(at now: Int) -> Int {
      guard now >= at, now - at < 60_000 else { return 0 }
      let remaining = 60 - (now - at) / 1000
      // 开启 900 秒评估只授权预览中的目标。原仓收尾没有新目标，不受此限制。
      guard deployment != nil else { return remaining }
      let (exchange, overflow) = now.addingReportingOverflow(status.serverOffsetMs ?? 0)
      guard !overflow, let target = nextTarget, exchange < target else { return 0 }
      return min(remaining, (target - exchange + 999) / 1000)
    }
    public let fifteenDigest: String?
    public let deployment: DemoDeployment.Package?
    public let pair: PairPlan?
    public var newPair: Bool { pair != nil && status.startedAt == nil && !exitsOnly }
    public var originalPairHistory: Bool { status.pairHistorical == true }
    public var nextTarget: Int? { DemoDeployment.nextTarget(at: at, offset: status.serverOffsetMs ?? 0) }
    public var lastTarget: Int? {
      guard let deployment else { return nil }
      return DemoDeployment.lastTarget(before: min(deployment.until, strategy?.rule.validUntilMs ?? deployment.until))
    }
    public var exitScope: String {
      let names = status.finishRemaining ?? status.riskOrderedLegs.map(\.instId)
      guard !names.isEmpty else { return "本次仅按原会话最新核验结果处理。" }
      return "原场涉及 " + names.joined(separator: "、") + "。归属或回执未核清的币种可能仍有余仓。"
    }
    public let strategy: RunStrategy?
    public let publicInput: Bool
    public let costAware: Bool
    public let strictCost: Bool
    public let rolling: Bool
    public let notionalPercent: Int
    public var budget: String {
      status.targetSummary(notionalPercent, slots: strategy?.capacity ?? 3, targetBps: strategy?.rule.targetBps)
    }
    public var fifteenReview: DemoSessionStatus.FifteenReview? {
      guard fifteenDigest != nil, !exitsOnly else { return nil }
      if status.startedAt != nil { return status.fifteenReview }
      if !rolling { return .single }
      if !costAware { return .hold }
      return strictCost ? .strict : .dynamic
    }
    public var usesPreviousTrial: Bool { status.reviewSha256 == DemoSessionStatus.trialReview }
    public var immediateFinish: Bool { action == .end && status.threeMinute == true }
    public var exitsOnly: Bool { status.resumeExits == true || (action == .recover && status.finishing == true) }
    public var exitStrategy: RunStrategy? { exitsOnly ? status.intentPolicy ?? status.strategy : nil }
  }

  public enum Mode: String, CaseIterable, Sendable {
    case monitor = "仅观察专户"
    case history = "ProvMO 0.1 · 历史复算"
    case experiment = "ProvMO 0.1 · 24 小时官方模拟实验"
    case three = "ProvMO 0.1 · 180 秒模拟探索"
    case fifteen = "ProvMO · 15 分钟模拟探索"
    case pair = "ProvMO · 15 分钟模拟交易"

    public var action: Action {
      switch self {
      case .monitor: return .monitor
      case .history: return .start
      case .experiment: return .experiment
      case .three, .fifteen, .pair: return .three
      }
    }
  }

  public var mode: Mode = .monitor {
    didSet { if oldValue != mode { cancel() } }
  }
  public var moduleCatalog = ModuleCatalog()
  public var pairSelection: FlowCheck? {
    didSet { if oldValue != pairSelection { moduleCatalog = ModuleCatalog(); moduleOption = nil; if mode == .pair && status?.startedAt == nil { cancel() } } }
  }
  public var moduleOption: DemoModules.Option? {
    didSet {
      if oldValue != moduleOption {
        moduleCash = false
        pairSeats = min(moduleOption?.limit ?? 5, max(moduleOption?.minimum ?? 2, pairSeats))
        cancel()
      }
    }
  }
  /// 只有明确读到空选择才可使用双腿，不能把尚未读取或失效的策略解释为空选择。
  public var hasModuleSelection: Bool {
    guard let saved = moduleCatalog.library else { return false }
    return saved.active.isEmpty ? moduleOption == nil : moduleOption?.id == saved.active
  }

  public mutating func finishModules(_ id: UUID, result: Result<DemoModules, Error>) {
    guard moduleCatalog.requestID == id else { return }
    moduleCatalog.finish(id, result: result)
    // 临时读失败沿用本次已核对的选择；成功读取时以后台持久化选择为准。
    if case .success(let saved) = result {
      let selected = saved.options.first { $0.id == saved.active }
      if moduleOption != selected { moduleOption = selected }
      if !hasModuleSelection { cancel() }
    }
  }

  public var canChooseModuleCash: Bool {
    moduleOption?.cash == true && !moduleCatalog.changingSelection
  }
  public var moduleCash = false {
    didSet { if oldValue != moduleCash { cancel() } }
  }
  public var pairSeats = 5 { didSet { if oldValue != pairSeats { cancel() } } }
  public var selectedPair: PairPlan? {
    if let status, status.state != .ended, status.startedAt != nil || status.resumeExits == true { return status.frozenPair }
    guard let item = pairSelection, item.operators, hasModuleSelection else { return nil }
    var choice = moduleOption?.choice
    if moduleCash {
      guard moduleOption?.cash == true else { return nil }
      choice?.budget = DemoSessionStatus.cashContract
      choice?.explore = moduleOption?.explore
    }
    guard pairSeats <= (moduleOption?.limit ?? 5) else { return nil }
    return PairPlan(version: item.version, manifest: item.manifest, strategy: moduleOption?.label ?? item.strategy,
      seats: pairSeats, module: choice, bps: moduleOption?.bps ?? 400)
  }
  public var deployment: DemoDeployment.Package? {
    didSet { if mode != .pair && oldValue != deployment && confirming?.exitsOnly != true { cancel() } }
  }
  public var useCatalog = false { didSet { if oldValue != useCatalog { cancel() } } }
  public var publicInput = false { didSet { if oldValue != publicInput { cancel() } } }
  public var strictCost = false { didSet { if oldValue != strictCost { cancel() } } }
  public var costAware = true { didSet { if oldValue != costAware { cancel() } } }
  public var rolling = true { didSet { if oldValue != rolling { cancel() } } }
  private var threeBudget = 0
  private var fifteenBudget = 0
  public var notionalPercent: Int {
    get { mode == .fifteen ? fifteenBudget : threeBudget }
    set {
      guard newValue != notionalPercent else { return }
      if mode == .fifteen { fifteenBudget = newValue } else { threeBudget = newValue }
      cancel()
    }
  }
  // 目录刷新可能短暂返回 nil。按完整规则摘要保留草稿，不能把库条目的默认 1 写回用户选择。
  private var limits: [String: Int] = [:]
  public var positionLimit: Int {
    get {
      guard let pick = nextStrategy else { return 1 }
      return limits[pick.digest] ?? (pick.rule.intent ? pick.rule.maxPositions : pick.rule.parameters ? 1 : pick.rule.five ? 5 : 1)
    }
    set {
      guard let pick = nextStrategy, newValue != positionLimit else { return }
      limits[pick.digest] = newValue
      cancel()
    }
  }
  public var nextStrategy: RunStrategy? {
    didSet { if mode != .pair && oldValue != nextStrategy { cancel() } }
  }
  private var selectedPlan: RunStrategy? { nextStrategy?.selecting(positionLimit) }
  public var selected: Bool {
    get { mode == .history }
    set { mode = newValue ? .history : .monitor }
  }
  private var submittedRevision: String?
  public var confirming: Confirmation?
  private var approvalID: UUID?
  public var configuring = false
  public var fault: DemoSessionFault?
  public private(set) var status: DemoSessionStatus?
  public private(set) var snapshotAt = 0

  public init() {}

  public mutating func receive(_ value: DemoSessionStatus?, at ms: Int) {
    if value?.state != status?.state || value?.sessionId != status?.sessionId
      || value?.revision != status?.revision
      || value?.configured != status?.configured || value?.verifiedAt != status?.verifiedAt
      || value?.verified != status?.verified || value?.source != status?.source
    {
      cancel()
      configuring = false
    }
    if value == nil || ((mode == .experiment || mode == .three || mode == .fifteen || mode == .pair) && status?.sessionId != value?.sessionId) {
      mode = .monitor
    }
    if confirming?.action == .retire && (value?.permitsRetirement != true || value?.finishRemaining != status?.finishRemaining) {
      cancel()
    }
    if let confirmation = confirming, confirmation.deployment != nil,
      confirmation.nextTarget != DemoDeployment.nextTarget(at: ms, offset: value?.serverOffsetMs ?? 0) {
      cancel()
    }
    if confirming?.action == .three && value?.permitsThree(at: ms, fifteen: mode == .fifteen || mode == .pair) != true { cancel() }
    if confirming?.pair != nil && (value?.frozenPair != status?.frozenPair
      || value?.startedAt != status?.startedAt || value?.pairHistorical != status?.pairHistorical) {
      cancel()
    }
    if confirming?.action == .experiment && value?.permitsExperiment(at: ms) != true { cancel() }
    status = value
    snapshotAt = ms
  }

  static func isFresh(_ at: Int, at now: Int) -> Bool {
    at > 0 && now >= at && now - at < 20_000
  }

  public func current(at now: Int) -> DemoSessionStatus? {
    guard Self.isFresh(snapshotAt, at: now) else { return nil }
    return status
  }

  public func allows(_ action: Action, at now: Int, modelReady: Bool) -> Bool {
    guard let status = current(at: now) else { return false }
    switch action {
    case .three:
      if mode == .pair {
        // 目录用于换件。新场以已选模块发起确认，后台按冻结摘要重新验签。
        if status.startedAt == nil && moduleCatalog.changingSelection { return false }
        guard let plan = selectedPair, plan.valid, status.permitsThree(at: now, fifteen: true),
          status.startedAt == nil || plan == status.frozenPair,
          status.resumeExits != true || plan == status.frozenPair,
          status.resumeExits == true || status.reviewRequired != true
        else { return false }
        return submittedRevision != status.revision && fault == nil
      }
      if status.pairManifest != nil { return false }
      if mode == .fifteen {
        let digest = status.resumeExits == true ? status.fifteenDigest : deployment?.digest
        if status.resumeExits != true {
          guard status.startedAt != nil || DemoSessionStatus.choices.contains(notionalPercent) else { return false }
          guard let target = DemoDeployment.nextTarget(at: now, offset: status.serverOffsetMs ?? 0),
            let deployment, deployment.valid, deployment.first <= target, target < deployment.until,
            let plan = status.startedAt == nil ? selectedPlan : status.intentPolicy,
            plan.valid, plan.rule.supports(900, at: target) else { return false }
        }
        return digest != nil && (status.startedAt == nil || status.fifteenDigest == digest)
          && status.permitsThree(at: now, fifteen: true) && submittedRevision != status.revision && fault == nil
      }
      if useCatalog && status.startedAt == nil {
        guard let selectedPlan, selectedPlan.rule.parameters || selectedPlan.rule.edition != nil, selectedPlan.valid else { return false }
      }
      return mode == .three && status.permitsThree(at: now) && submittedRevision != status.revision && fault == nil
    case .experiment:
      return mode == .experiment && modelReady && status.permitsExperiment(at: now)
        && submittedRevision != status.revision && fault == nil
    case .monitor:
      return mode == .monitor && status.source == .official && status.verified
        && status.configured == true
        && status.canObserve == true && status.orderAccess == false && fault == nil
    case .start:
      return status.source == .official && status.verified && status.configured == true
        && status.canStart == true && !status.unresolved && selected
        && modelReady && status.problem == nil && fault == nil
    case .retire: return status.permitsRetirement && submittedRevision != status.revision
    case .recover: return status.permitsRecovery && submittedRevision != status.revision
    case .end: return status.canEnd
    case .delete: return status.canEdit && status.configured == true
    }
  }

  public mutating func cancel() {
    confirming = nil
    approvalID = nil
  }

  public mutating func prepare(_ action: Action, at now: Int, modelReady: Bool) {
    guard let status, allows(action, at: now, modelReady: modelReady) else {
      cancel()
      return
    }
    let pick = mode == .fifteen ? (status.startedAt == nil ? selectedPlan : status.intentPolicy)
      : (status.startedAt != nil ? status.strategy : (useCatalog ? selectedPlan : nil))
    let target = status.startedAt == nil ? notionalPercent : status.budgetChoice
    confirming = Confirmation(action: action, at: now, status: status,
      fifteenDigest: action == .three && mode == .fifteen ? status.fifteenDigest ?? deployment?.digest : nil,
      deployment: action == .three && mode == .fifteen && status.resumeExits != true ? deployment : nil,
      pair: action == .three && mode == .pair ? selectedPair : nil,
      strategy: action == .three && mode != .pair && status.resumeExits != true ? pick : nil,
      publicInput: status.startedAt == nil ? publicInput : status.featureSha256 != nil,
      costAware: status.startedAt == nil ? costAware : status.reviewSha256 != DemoSessionStatus.legacyReview,
      strictCost: status.startedAt == nil ? strictCost : status.reviewSha256 == DemoSessionStatus.reviewContract,
      rolling: status.startedAt == nil ? rolling : status.reviewSha256 != nil, notionalPercent: target)
    approvalID = confirming?.id
  }

  /// 不能将旧账户、旧时点或上个会话的同意沿用到新会话。
  public mutating func confirm(_ proposal: Confirmation, at now: Int, modelReady: Bool)
    -> DemoSessionRequest?
  {
    guard approvalID == proposal.id else { return nil }
    defer { cancel() }
    guard let status, proposal.remainingSeconds(at: now) > 0,
      status.sessionId == proposal.status.sessionId, status.state == proposal.status.state,
      status.revision == proposal.status.revision, status.resumeExits == proposal.status.resumeExits,
      status.featureSha256 == proposal.status.featureSha256,
      status.reviewSha256 == proposal.status.reviewSha256,
      status.strategy == proposal.status.strategy, status.budgetChoice == proposal.status.budgetChoice,
      status.intentPolicy == proposal.status.intentPolicy, status.fifteenDigest == proposal.status.fifteenDigest,
      status.frozenPair == proposal.status.frozenPair,
      status.source == proposal.status.source, status.verifiedAt == proposal.status.verifiedAt,
      allows(proposal.action, at: now, modelReady: modelReady)
    else { return nil }
    switch proposal.action {
    case .monitor: return .monitor
    case .three:
      // 本机拒绝过期确认时没有产生请求，不能提前占用后台版本的防重标记。
      if mode == .pair {
        guard let plan = proposal.pair, plan == selectedPair,
          status.startedAt == proposal.status.startedAt,
          status.pairHistorical == proposal.status.pairHistorical
        else { return nil }
        submittedRevision = status.revision
        return .pair(plan, finish: proposal.exitsOnly, historical: proposal.newPair)
      }
      if let digest = proposal.fifteenDigest, !proposal.exitsOnly {
        guard proposal.nextTarget == DemoDeployment.nextTarget(at: now, offset: status.serverOffsetMs ?? 0),
          proposal.deployment == deployment, let plan = proposal.strategy,
          plan == (status.startedAt == nil ? selectedPlan : status.intentPolicy)
        else { return nil }
        submittedRevision = status.revision
        return .planned(digest, plan, proposal.fifteenReview, proposal.notionalPercent)
      }
      submittedRevision = status.revision
      if proposal.exitsOnly {
        if let digest = proposal.fifteenDigest { return .fifteen(digest, finish: true) }
        return .resumeNow
      }
      if (proposal.rolling || proposal.publicInput) && !proposal.exitsOnly {
        return .configuredThree(proposal.strategy, proposal.notionalPercent, proposal.rolling, proposal.publicInput, proposal.costAware, proposal.strictCost, previousTrial: proposal.usesPreviousTrial)
      }
      if proposal.notionalPercent != 0 && !proposal.exitsOnly { return .sized(proposal.strategy, proposal.notionalPercent) }
      if let pick = proposal.strategy { return .catalog(pick) }
      return .three
    case .experiment:
      submittedRevision = status.revision
      return .experiment
    case .start: return .start
    case .retire:
      guard status.finishRemaining == proposal.status.finishRemaining else { return nil }
      submittedRevision = status.revision
      return .retire
    case .recover:
      submittedRevision = status.revision
      return .recover
    case .end: return status.threeMinute == true ? .finishNow : .end
    case .delete: return .delete
    }
  }
}

extension DemoSessionStatus {
  public struct TrendPoint: Identifiable, Sendable {
    public let id: Int
    public let date: Date
    public let value: Double
    public let equity: String
    public let segment: Int
  }
  public var trend: [TrendPoint] {
    guard verified, source == .official, account != nil else { return [] }
    var prior: Int?
    var segment = 0
    return (series ?? []).compactMap { point in
      guard let value = Double(point.equity), value.isFinite else {
        segment += 1
        return nil
      }
      if let prior, point.at - prior >= 20_000 { segment += 1 }
      prior = point.at
      return TrendPoint(id: point.at, date: point.date, value: value, equity: point.equity, segment: segment)
    }
  }
}
