import Foundation

extension DemoSessionStatus {
  public enum SignalFilter: String, CaseIterable, Sendable {
    case all = "全部"
    case long = "做多"
    case short = "做空"
    case flat = "空仓"
    case gap = "缺数"
    case reused = "沿用"

    func includes(_ point: ThreePoint) -> Bool {
      if self == .all { return true }
      if point.reused == true { return self == .reused }
      switch self {
      case .long: return point.side == "long"
      case .short: return point.side == "short"
      case .flat: return point.side == "flat"
      case .gap: return point.probabilityUp == nil
      default: return false
      }
    }
  }

  public func filteredSignals(_ filter: SignalFilter, search: String = "") -> [ThreePoint] {
    let word = search.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
    return (scanRows ?? threePoints ?? []).filter {
      filter.includes($0) && (word.isEmpty || $0.instId.contains(word))
    }
  }

  public func filteredFifteen(_ filter: SignalFilter, search: String = "") -> [FifteenRow] {
    let word = search.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
    return (fifteenRows ?? []).filter { row in
      guard word.isEmpty || row.instId.contains(word) else { return false }
      switch filter {
      case .all: return true
      case .long: return row.side == "long"
      case .short: return row.side == "short"
      case .flat: return row.side == "flat"
      case .gap: return row.phase == "gap"
      case .reused: return false
      }
    }
  }

  public var scanQueueLabel: String {
    state == .running && threeScan?.scanDone == nil ? "待扫描" : "未覆盖"
  }

  public var closeGuidance: String {
    if state == .ended {
      if finishStep == "completed", let elapsed = finishElapsedMs, let count = finishCount {
        return String(format: "已结案 · 核清 %d 币 · 收尾用时 %.2f 秒", count, Double(elapsed) / 1000)
      }
      return "本场已结束，历史成交和退出记录可在委托与成交页查看。"
    }
    if permitsRetirement { return "原只减仓委托仍在核对。若已手动平仓，可只读核对结案，不会补发。" }
    if finishing == true || resumeExits == true { return finishSummary }
    if permitsRecovery { return "请复核原会话。复核通过前不提交委托。" }
    if !verified { return "尚未核实专户。请先验证原账户，不能按空仓处理。" }
    if state == .paused { return "暂停期间只读复核。需要管理原仓时请确认收尾。" }
    if portfolio?.checkingReceipt == true { return "正在按原编号核对委托，核清前保留对应席位。" }
    if pending == true { return "原委托尚未核清，请查看逐币回执。不会重复提交。" }
    if reviewRequired == true { return "请核对原委托和余仓。新增已暂停。" }
    if state == .running && threeMinute == true {
      return "确认结束后停止新增，只对归属已核实的原仓发出只减仓委托。"
    }
    return title
  }
}

extension DemoSessionControls {
  /// 只读状态已经表明原场有退出任务时才允许发起确认。仍由 confirm 校验同一快照和用户授权。
  public func canPrepareExits(at now: Int) -> Bool {
    guard current(at: now)?.resumeExits == true else { return false }
    var draft = self
    draft.mode = current(at: now)?.pairManifest != nil ? .pair : current(at: now)?.horizonSeconds == 900 ? .fifteen : .three
    return draft.allows(.three, at: now, modelReady: false)
  }

  public mutating func prepareExits(at now: Int) {
    guard canPrepareExits(at: now) else { cancel(); return }
    mode = current(at: now)?.pairManifest != nil ? .pair : current(at: now)?.horizonSeconds == 900 ? .fifteen : .three
    prepare(.three, at: now, modelReady: false)
  }
}
