import Foundation

#if os(macOS)
  import CryptoKit
  import Darwin
#else
  import Glibc
#endif

/// 主动保存到本地。控制服务只返回白名单 JSONL，永远收不到目标文件路径。
public enum DemoResearch {
  public struct Cursor: Encodable, Hashable, Sendable {
    let through, before, at: Int?
    public init() {
      through = nil
      before = nil
      at = nil
    }
    fileprivate init(_ page: Page) {
      through = page.through
      before = page.before
      at = page.at
    }
  }

  public struct Page: Decodable, Sendable {
    let schema, sessionId, sha256: String
    let lines: [String]
    let through, at: Int
    let before: Int?
    let dayStart, dayEnd, duplicates, recordedCount: Int?
  }

  private struct Block: Encodable {
    let count: Int
    let sha256: String
  }

  private struct Manifest: Encodable {
    let schema = "autosali.provmo.v1"
    let kind = "manifest"
    let timeUnit = "UTC_ms"
    let currency = "USDT"
    let unknown = "null"
    var labelRule = "close[t+23h] > open[t]"
    let excluded = [
      "account_identity", "credentials", "private_requests", "errors_raw", "checkpoint",
    ]
    let independent = false
    let a13Eligible = false
    let a13Exclusions = [
      "unsupported_venue", "missing_D_V_and_baselines", "no_independent_witness",
      "missing_source_manifests", "missing_native_unit_evidence", "no_custodian_finality",
    ]
    let sessionId: String?
    let source: String
    let at: Int
    var dayStart, dayEndExclusive, through, sessionCount, duplicateFills, recordedCount: Int?
    var timeZone, scope, completeness: String?
    var cutoffUtcMs = 0
    var threeMinuteMature, fifteenMinuteMature: Int?
    var counts: [String: Int] = [:]
    var blocks: [Block] = []
    var sha256: String?
  }

  public struct Summary: Sendable {
    public let count, labels, fills, cutoff: Int
    public var sessions = 1
  }

  public static func dayBounds(_ date: Date) throws -> (start: Int, end: Int) {
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = ShanghaiClock.zone
    guard let day = calendar.dateInterval(of: .day, for: date) else { throw ClientError.mismatch }
    return (Int(day.start.timeIntervalSince1970) * 1000, Int(day.end.timeIntervalSince1970) * 1000)
  }

  private struct PageCheck {
    var scopeID: String
    var events = Set<String>()
    var sessions = Set<String>()
    var duplicates = 0
  }

  /// 即使本机后台意外带上额外的私有列，也不能将未经审查的字段原封不动写入文件。
  private static let fields: Set<String> = [
    "faultRttMs","faultOffsetMs","faultSampleAgeMs","faultKind","faultStage","faultEndpoint","faultFirst","faultLast","faultCount","faultRecovered","faultRequestId",
    "tradeAction","entryCheck","submittedAt","positionDecision","faultRetryAt","faultBillType","faultBillSubType","faultCode","faultHTTP","faultCheck","faultPending",
    "strategyProtocol","strategyMinProtocol","strategyBeforeProtocol","strategyCap",
    "strategyId","strategyVersion","strategySha256","strategyLong","strategyShort","strategyLongProbBps","strategyShortProbBps","strategyTakeProfitBps","strategyStopLossBps","strategyLimit","strategyFloor","strategyMin","strategyMax",
    "sizeCaps","featureSha256","featureTick","featureLot","demoTick","demoLot","faceValue","requestedLimit",
    "reductionsPerHour","symbolTotals","predictedLong","predictedShort","predictedFlat","openedLong","openedShort","closedOrders","fillCount","costSkipped",
    "exitProjectionBps","priorProjectionBps","reentryGainBps","edgeBps","switchCostBps","edgeAfterCostBps","futureFeeBps","spreadCostBps","impactCostBps","bufferBps","weakWindows","comparedSymbol","actualFeeBps","fillNet",
    "reviewSha256","reviewCode","reviewId","extensions","firstOpenedAt","reviewedAt","previousExitAt",
    "nextReviewAt","holdQuoteAt","holdFeeBps","holdSpreadBps","holdSlippageBps",
    "cashPool","cashPerSeat","cashRemaining","cashReserve","exitReserve","usedMargin","fullBudget","sizingSha256","notionalPercent","targetQty","plannedQty","sizeReason","zeroMinutes","lastZeroAt","volumeField","marketEnvironment",
    "unifiedBuild", "unifiedSha256", "gapReason", "portfolioItems", "portfolioVerified", "riskNormal", "riskBackup", "gross",
    "reservedMargin", "grossLimit", "grossExcess", "budgetState", "normalLimit", "backupLimit",
    "scanPublicExcluded","scanAt", "scanDone", "scanStatus", "scanSymbols", "scanEligible", "scanVisited", "scanRemaining",
    "scanTotal", "scanUnsupported", "scanPredicted", "scanQuoteExcluded", "scanRefused", "scanReused",
    "modelDomain", "quoteAt", "spreadBps", "estimatedCostBps", "shadowLongBps", "shadowShortBps",
    "shadowFlatBps", "marketReturnBps", "matureLongBps", "matureShortBps", "matureFlatBps",
    "independent", "a13Eligible", "recordedUtc", "fillUtc", "observedDelayMs", "feeCost",
    "inputEndExclusive", "witnessedAt", "finalizedAt", "verifiedAt", "matureAt",
    "receivedAt", "experimentSha256", "forecastKeySha256", "requestSha256", "recordSha256",
    "readerSha256", "manifestSha256", "startedAt", "nextTargetAt", "sampledAt",
    "changeAmount", "changePercent", "netTransfers", "tradingFees", "fundingTotal", "billsThrough",
    "publicBarsSha256", "hours", "a13Issues",
    "assessedAt", "nextAt", "markAt", "barMs", "horizonMs", "cadenceMs", "markPx", "reused",
    "trainingEligible", "inputVolumes", "expectedReturnBps", "comparisonSide", "costBps", "modelExecutionEnabled",
    "schema", "kind", "source", "recordedAt", "sessionId", "eventId",
    "instId", "decisionId", "clOrdId", "side", "referencePx", "ordId", "reason",
    "predictionId", "model", "ruleVersion", "inputCloses", "dataSource", "referenceAt",
    "predictionKind", "labelStatus", "probabilityUp", "result", "inputSha256", "modelDigest",
    "modelSha256", "signalAt", "generatedAt", "inputStart", "inputEnd", "targetStart", "targetEnd",
    "availableAt", "targetOpen", "targetClose", "labelUp", "state", "ordType", "reduceOnly",
    "createdAt", "updatedAt", "sz", "px", "accFillSz", "tradeId", "fillTime", "fillPx", "fillSz",
    "fee", "feeCcy", "fillPnl", "slippageBps", "slippageSource", "equity", "available", "upl",
    "realizedPnl", "fees", "fundingFee", "balanceAt", "positions", "openOrders", "stops",
  ]

  private static func reviewed(_ event: [String: Any], kind: String) -> Bool {
    let positions: Set<String> = [
      "currentNet","sessionNet","currentGross","exitEstimate","symbol", "net", "average", "mark", "upl", "realizedPnl", "fee", "fundingFee", "updatedAt",
    ]
    func scalar(_ value: Any) -> Bool {
      value is NSNull || value is NSNumber || value is String
    }
    let fifteen = event["horizon_seconds"] != nil
    if fifteen {
      guard validFifteen(event, kind: kind) else { return false }
    } else if kind == "forecast" || event["model"] as? String == DemoSessionStatus.fifteenName
      || event["experimentSha256"] as? String == DemoSessionStatus.fifteenContract
      || event["experimentSha256"] as? String == legacyFifteenContract { return false }
    if let policy = event["featureSha256"], policy as? String != DemoSessionStatus.publicContract { return false }
    if let source = event["marketEnvironment"] as? String, source != "fixture" {
      let live = event["featureSha256"] != nil
      guard source == (live ? "okx_public" : "okx_demo"),
        event["dataSource"] as? String == (live ? "okx_anonymous_trade_candles_1m" : "okx_public_history_candles_1m") else { return false }
    }
    if !fifteen, let policy = event["reviewSha256"], ![DemoSessionStatus.dynamicReview,DemoSessionStatus.trialReview,DemoSessionStatus.reviewContract,DemoSessionStatus.legacyReview].contains(policy as? String ?? "") { return false }
    if let value = event["budgetState"] {
      let allowed = ["open","full","drift","symbol_drift","risk_cap","gross_cap","margin_cap","available"]
      guard kind == "account", allowed.contains(value as? String ?? "") else { return false }
    }
    if let code = event["reviewCode"] {
      let codes = ["renew","reverse","flat","input","stale","limit","risk","market","cost","depth","stop","strategy_profit","strategy_stop","finish","recovery",
        "manual","unknown_order","pending_order","position_set","open_orders","protection_count","seat_cap","leg_issue","position_size","entry_price","protection","risk_cap","gross_cap","margin_cap","available","risk_data"]
      guard kind == "risk", codes.contains(code as? String ?? ""),
        fifteen || event["reviewSha256"] != nil else { return false }
      if !fifteen || event["extensions"] != nil {
        guard let count = event["extensions"] as? Int, (0...9).contains(count) else { return false }
      }
    }
    if event["fullBudget"] != nil || event["sizingSha256"] as? String == DemoSessionStatus.cashContract {
      guard event["fullBudget"] as? Bool == true, event["notionalPercent"] as? Int == 0,
        event["sizingSha256"] as? String == DemoSessionStatus.cashContract else { return false }
    }
    if let value = event["notionalPercent"] {
      guard let percent = value as? Int, DemoSessionStatus.percentages.contains(percent),
        percent == 0 || event["sizingSha256"] as? String == DemoSessionStatus.sizingContract else { return false }
    }
    let version = event["strategyVersion"] as? String
    let parameters = event["strategyProtocol"] as? String == StrategyRule.parameterSchema
    if !parameters && (event["strategyProtocol"] != nil || event["strategyCap"] != nil
      || event["strategyMinProtocol"] != nil || event["strategyBeforeProtocol"] != nil
      || event["experimentSha256"] as? String == DemoSessionStatus.parameterContract) { return false }
    let hasExits = parameters || version == "4.0.0" || version == StrategyEdition.current.version
    if hasExits {
      guard event["strategyLimit"] != nil, event["strategyLongProbBps"] != nil
      else { return false }
    } else if !fifteen && (event["strategyTakeProfitBps"] != nil || event["strategyStopLossBps"] != nil
      || event["experimentSha256"] as? String == DemoSessionStatus.exitContract
      || ["strategy_profit", "strategy_stop"].contains(event["reviewCode"] as? String ?? "")) {
      return false
    }
    if let limit = event["strategyLimit"] {
      guard let count = limit as? Int, (1...5).contains(count),
        let digest = event["strategySha256"] as? String, digest.count == 64 else { return false }
      if let legs = event["portfolioItems"] as? [[String: Any]], legs.count > count { return false }
      let contract = event["experimentSha256"] as? String
      if parameters {
        guard contract == nil || contract == DemoSessionStatus.parameterContract,
          event["strategyMin"] == nil, event["strategyMax"] == nil,
          event["strategyLong"] == nil, event["strategyShort"] == nil,
          let id = event["strategyId"] as? String, let version,
          let cap = event["strategyCap"] as? Int, count <= cap,
          let floor = event["strategyFloor"] as? Int else { return false }
        let rule = StrategyRule(id: id, version: version, engine: "autosali.direction.3m.v4",
          minApp: nil, maxAppExclusive: nil, minProtocol: event["strategyMinProtocol"] as? String,
          beforeProtocol: event["strategyBeforeProtocol"] as? String,
          risk: "isolated-net-no-add-reduce-only.v1", modelCapability: "demo.probability-return.180.v1",
          universe: nil, horizons: nil, symbols: nil, validFromMs: nil, validUntilMs: nil,
          targetBps: nil, tailBps: nil, rebalanceEvery: nil, allowExtrapolation: nil, coverCosts: nil,
          schema: StrategyRule.parameterSchema, longPercent: nil, shortPercent: nil,
          longProbBps: event["strategyLongProbBps"] as? Int, shortProbBps: event["strategyShortProbBps"] as? Int,
          horizonSeconds: 180, floorBps: floor, comparisonBps: 10, maxPositions: cap,
          takeProfitBps: event["strategyTakeProfitBps"] as? Int, stopLossBps: event["strategyStopLossBps"] as? Int)
        guard rule.validParameters(digest: digest) else { return false }
      } else if event["strategyLongProbBps"] != nil || event["strategyShortProbBps"] != nil {
        guard let id = event["strategyId"] as? String, let plan = RunStrategy.fivePreset(id),
          RunStrategy.matchesProfile(id: id, version: version, minApp: event["strategyMin"] as? String,
            maxApp: event["strategyMax"] as? String, digest: digest, exits: hasExits),
          event["strategyLongProbBps"] as? Int == plan.long,
          event["strategyShortProbBps"] as? Int == 10000 - plan.long,
          event["strategyFloor"] as? Int == plan.floor,
          event["strategyLong"] == nil, event["strategyShort"] == nil else { return false }
        if hasExits {
          guard let exits = RunStrategy.exitPreset(id),
            event["strategyTakeProfitBps"] as? Int == exits.profit,
            event["strategyStopLossBps"] as? Int == exits.loss,
            contract == nil || contract == DemoSessionStatus.exitContract else { return false }
        } else {
          guard contract == nil || contract == DemoSessionStatus.fiveContract else { return false }
        }
      } else {
        guard count <= 3, contract == nil || contract == DemoSessionStatus.multiContract ||
          (contract == DemoSessionStatus.catalogContract && count == 1) else { return false }
      }
    }
    if event.keys.contains(where: { $0.hasPrefix("fault") }) {
      guard kind == "error", let raw = try? JSONSerialization.data(withJSONObject:event),
        let diagnostic = try? JSONDecoder().decode(RunDiagnostic.self, from:raw), diagnostic.valid else { return false }
    }
    return event.allSatisfy { key, value in
      guard fields.contains(key) || (fifteen && fifteenFields.contains(key)) else { return false }
      if key == "entryCheck" {
        guard kind == "order", event["state"] as? String == "rejected",
          let code = value as? String else { return false }
        return RunDiagnostic.entryChecks[code] != nil
      }
      if key == "tradeAction" {
        guard kind == "fill" || kind == "order" else { return false }
        if value is NSNull { return true }
        guard let action = value as? String, let side = event["side"] as? String,
          let reduce = event["reduceOnly"] as? Bool, ["buy","sell"].contains(side) else { return false }
        let expected = reduce ? (side == "buy" ? "close_short" : "close_long")
          : (side == "buy" ? "open_long" : "open_short")
        return action == expected
      }
      if key == "positionDecision" { return kind == "risk" && value as? String == "hold" }
      if key == "submittedAt" { return kind == "order" && (value is NSNull || (value as? Int ?? 0) > 0) }
      if key == "sizeCaps" {
        guard kind == "risk", let caps = value as? [String:String],
          Set(caps.keys) == Set(DemoSessionStatus.sizeReasons.keys).subtracting(["lot"]) else { return false }
        return caps.values.allSatisfy { Double($0)?.isFinite == true }
      }
      if key == "portfolioItems" {
        let allowed: Set<String> = ["instId","direction","covered","reducing","report","quantity","filled",
          "normalPx","backupPx","exitAt","reservedMargin","riskNormal","riskBackup","gross","margin","notional"]
        guard kind == "account", let legs = value as? [[String: Any]], legs.count <= (event["strategyLimit"] as? Int ?? event["intentLimit"] as? Int ?? (fifteen ? 1 : 3)) else { return false }
        let planned = allowed.union(["plannedMargin", "plannedNotional", "leverage"])
        return legs.allSatisfy { leg in
          guard leg.values.allSatisfy(scalar) else { return false }
          if Set(leg.keys) == allowed { return true }
          return event["fullBudget"] as? Bool == true && Set(leg.keys) == planned
            && (1...10).contains(leg["leverage"] as? Int ?? 0)
        }
      }
      if key == "scanSymbols" {
        guard kind == "risk", event["predictionKind"] as? String == "three_scan",
          [DemoSessionStatus.parameterContract, DemoSessionStatus.exitContract, DemoSessionStatus.fiveContract, DemoSessionStatus.multiContract, DemoSessionStatus.catalogContract, DemoSessionStatus.exploreContract, DemoSessionStatus.v2ExploreContract].contains(event["experimentSha256"] as? String ?? ""),
          let names = value as? [String], names.count <= 32 else { return false }
        return names.allSatisfy { $0.range(of: #"\A[A-Z0-9]{1,40}-USDT-SWAP\z"#, options: .regularExpression) != nil }
      }
      if key == "trainingEligible" { return kind == "risk" && value as? Bool == false }
      if key == "a13Issues", !(value is NSNull) {
        guard let issues = value as? [String], ["decision", "order", "fill"].contains(kind) else {
          return false
        }
        let known: Set<String> = [
          "venue", "independent_witness", "source_manifests", "logged_utc", "fixture",
          "dual_models_and_references", "training_timeline", "before_target", "input_window",
          "input_evidence", "modelSha256", "modelDigest", "p", "paper_event_chain",
          "unit_dictionary", "position_before_after",
        ]
        return known.isSuperset(of: issues)
      }
      if key == "symbolTotals" {
        guard kind == "account", let totals = value as? [[String: Any]] else { return false }
        let allowed: Set<String> = ["grossRealized","actualFees","actualFunding","netRealized","sessionNet"]
        for var total in totals {
          guard let name = total.removeValue(forKey:"symbol") as? String,
            name.range(of: #"\A[A-Z0-9]{1,40}-USDT-SWAP\z"#, options:.regularExpression) != nil,
            Set(total.keys)==allowed,
            total.values.allSatisfy({ $0 is NSNull || Double($0 as? String ?? "")?.isFinite == true })
          else { return false }
        }
        return true
      }
      if key == "positions", !(value is NSNull) {
        guard kind == "account", let items = value as? [[String: Any]] else { return false }
        return items.allSatisfy {
          positions.isSuperset(of: $0.keys) && $0.values.allSatisfy(scalar)
        }
      }
      if (key == "inputCloses" || key == "inputVolumes"), kind == "risk",
        event["predictionKind"] as? String == "three_minute" {
        guard let numbers = value as? [String], numbers.count == 31,
          event["model"] as? String == DemoSessionStatus.threeName,
          event["modelExecutionEnabled"] as? Bool == false, event["trainingEligible"] as? Bool == false,
          [DemoSessionStatus.parameterContract, DemoSessionStatus.exitContract, DemoSessionStatus.fiveContract, DemoSessionStatus.multiContract, DemoSessionStatus.catalogContract, DemoSessionStatus.exploreContract, DemoSessionStatus.v2ExploreContract, DemoSessionStatus.oldExploreContract].contains(event["experimentSha256"] as? String ?? ""),
          event["horizonMs"] as? Int == 180_000 else { return false }
        return numbers.allSatisfy {
          $0.range(of: #"\A[0-9]{1,32}(?:\.[0-9]{1,32})?\z"#, options: .regularExpression) != nil
        }
      }
      if key == "inputVolumes" { return false }
      if key == "inputCloses", !(value is NSNull) {
        let shadow = kind == "risk" && event["predictionKind"] as? String == "hourly_shadow"
          && event["trainingEligible"] as? Bool == false && event["labelStatus"] as? String == "excluded"
        guard kind == "decision" || shadow, let closes = value as? [String] else { return false }
        return closes.count == 25 && closes.allSatisfy {
          $0.range(of: #"\A[0-9]{1,32}(?:\.[0-9]{1,32})?\z"#, options: .regularExpression) != nil
        }
      }
      return scalar(value)
    }
  }

  private static func block(
    _ page: Page, session: DemoObservation.Session?, manifest: inout Manifest,
    check: inout PageCheck
  )
    throws -> Data
  {
    guard page.schema == manifest.schema, page.sessionId == check.scopeID,
      page.at == manifest.at, page.at > 0, !page.lines.isEmpty, page.lines.count <= 240,
      [page.sessionId, page.sha256].allSatisfy({
        $0.range(of: #"\A[0-9a-f]{64}\z"#, options: .regularExpression) != nil
      })
    else { throw ClientError.mismatch }
    var data = Data()
    for line in page.lines {
      let bytes = Data(line.utf8)
      guard !line.contains("\n"), !line.contains("\r"),
        let event = try JSONSerialization.jsonObject(with: bytes) as? [String: Any],
        event["schema"] as? String == page.schema, let sid = event["sessionId"] as? String,
        event["independent"] as? Bool == false, event["a13Eligible"] as? Bool == false,
        let kind = event["kind"] as? String, let source = event["source"] as? String,
        reviewed(event, kind: kind),
        [
          "session", "decision", "order", "fill", "account", "risk", "error", "protection",
          "market_label", "forecast",
        ].contains(kind)
      else { throw ClientError.mismatch }
      guard sid.range(of: #"\A[0-9a-f]{64}\z"#, options: .regularExpression) != nil,
        page.dayStart != nil || sid == page.sessionId else { throw ClientError.mismatch }
      // 历史离线夹具可以没有事件号。正式会话和按日导出均需逐页排重。
      if session?.source != .fixture || event["eventId"] != nil {
        guard let id = event["eventId"] as? String,
          id.range(of: #"\A[0-9a-f]{64}\z"#, options: .regularExpression) != nil,
          check.events.insert(id).inserted else { throw Failure.cursor }
        if kind != "market_label" {
          guard let at = event["recordedAt"] as? Int, at >= (page.dayStart ?? 1), at <= page.at
          else { throw Failure.cursor }
        }
      }
      check.sessions.insert(sid)
      if session?.source == .fixture {
        guard source == "fixture" else { throw ClientError.mismatch }
      } else if kind == "market_label" {
        guard source == "okx_public_history_candles_1H" else { throw ClientError.mismatch }
      } else {
        guard source == "local" || source == (session?.source ?? .official).rawValue,
          source != "local" || !["fill", "account"].contains(kind),
          source != "okx_demo" || ["account", "order", "fill", "protection"].contains(kind),
          event["dataSource"] as? String != "fixture"
        else {
          throw ClientError.mismatch
        }
      }
      if event["horizon_seconds"] as? Int == 900 {
        manifest.labelRule = "close[t+900s] > close[t]"
        if event["predictionKind"] as? String == "fifteen_minute_label" {
          manifest.fifteenMinuteMature = (manifest.fifteenMinuteMature ?? 0) + 1
        }
      } else if event["model"] as? String == DemoSessionStatus.threeName {
        manifest.labelRule = "close[t+180s] > close[t]"
      }
      if event["predictionKind"] as? String == "three_minute_label", event["labelStatus"] as? String == "mature" {
        manifest.threeMinuteMature = (manifest.threeMinuteMature ?? 0) + 1
      }
      manifest.counts[kind, default: 0] += 1
      data.append(bytes)
      data.append(10)
    }
    #if os(macOS)
      let digest = SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
      guard digest == page.sha256 else { throw ClientError.mismatch }
    #endif
    manifest.blocks.append(Block(count: page.lines.count, sha256: page.sha256))
    return data
  }

  public static func save(
    session: DemoObservation.Session, to file: URL,
    load: @Sendable (DemoObserveQuery) async throws -> DemoObservation
  ) async throws -> Summary {
    try await write(session: session, day: nil, to: file, load: load)
  }

  public static func saveDay(
    _ date: Date, to file: URL,
    load: @Sendable (DemoObserveQuery) async throws -> DemoObservation
  ) async throws -> Summary {
    try await write(session: nil, day: dayBounds(date), to: file, load: load)
  }

  private static func write(
    session: DemoObservation.Session?, day: (start: Int, end: Int)?, to file: URL,
    load: @Sendable (DemoObserveQuery) async throws -> DemoObservation
  ) async throws -> Summary {
    let folder = file.deletingLastPathComponent()
    guard file.isFileURL, file.pathExtension.lowercased() == "jsonl",
      file.lastPathComponent.lowercased() != "redacted-simulation.jsonl"
    else {
      throw ClientError.mismatch
    }
    #if os(macOS)
      guard let attributes = try? folder.resourceValues(forKeys: [.volumeIsLocalKey, .isUbiquitousItemKey]),
        attributes.volumeIsLocal == true, attributes.isUbiquitousItem != true
      else { throw Failure.localFolder }
    #endif
    if FileManager.default.fileExists(atPath: file.path) { throw Failure.exists }
    let temp = folder.appendingPathComponent(".autosali-" + UUID().uuidString)
    let fd = open(temp.path, O_CREAT | O_EXCL | O_WRONLY | O_NOFOLLOW, mode_t(0o600))
    guard fd >= 0 else { throw Failure.write }
    let handle = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
    var closed = false
    defer {
      if !closed { try? handle.close() }
      _ = unlink(temp.path)
    }

    var cursor = Cursor()
    let source = session?.source.rawValue ?? "local_and_okx_demo"
    var result = Manifest(sessionId: nil, source: source, at: 0)
    var check = PageCheck(scopeID: "")
    #if os(macOS)
      var sha = SHA256()
    #endif
    while true {
      try Task.checkCancellation()
      let query = DemoObserveQuery(sessionId: session?.id, export: cursor, dayStart: day?.start)
      let data = try await load(query).checked(for: query)
      try Task.checkCancellation()
      if let day, cursor.through == nil, data.export == nil {
        return Summary(count: 0, labels: 0, fills: 0, cutoff: min(data.at, day.end - 1), sessions: 0)
      }
      guard data.sessionId == session?.id, data.session?.source == session?.source,
        let page = data.export, page.at <= data.at, page.through > 0,
        page.dayStart == day?.start, page.dayEnd == day?.end,
        cursor.through == nil || page.through == cursor.through,
        page.before.map({ $0 > 0 && $0 <= page.through && $0 < (cursor.before ?? Int.max) }) ?? true
      else { throw Failure.cursor }
      if cursor.through == nil {
        check.scopeID = page.sessionId
        result = Manifest(sessionId: day == nil ? page.sessionId : nil, source: source, at: page.at)
        result.through = page.through
        if let total = page.recordedCount {
          guard total > 0 else { throw Failure.cursor }
          result.recordedCount = total
        }
        if let day {
          guard page.recordedCount != nil else { throw Failure.cursor }
          result.dayStart = day.start
          result.dayEndExclusive = day.end
          result.timeZone = "Asia/Shanghai"
          result.scope = "recordedAt_local_and_okx_demo"
        }
      } else if page.recordedCount != nil && page.recordedCount != result.recordedCount {
        throw Failure.cursor
      }
      if let day {
        guard day.start <= page.at, page.at < day.end,
          let copies = page.duplicates, (0...Int.max / 2).contains(copies),
          check.duplicates <= Int.max - copies
        else { throw ClientError.mismatch }
        check.duplicates += copies
      }
      let bytes = try block(page, session: session, manifest: &result, check: &check)
      #if os(macOS)
        sha.update(data: bytes)
      #endif
      do { try handle.write(contentsOf: bytes) } catch { throw Failure.write }
      if page.before == nil { break }
      cursor = Cursor(page)
    }
    #if os(macOS)
      result.sha256 = sha.finalize().map { String(format: "%02x", $0) }.joined()
    #endif
    result.cutoffUtcMs = result.at
    if let total = result.recordedCount {
      let rows = check.events.count - (result.counts["market_label"] ?? 0)
      guard rows > 0, total - rows == check.duplicates else { throw Failure.cursor }
    }
    if let day {
      result.sessionCount = check.sessions.count
      result.duplicateFills = check.duplicates
      result.labelRule = "per event: 24h, 180s or 900s"
      result.completeness = result.at == day.end - 1 ? "recorded_day_only" : "recorded_to_cutoff"
    }
    let encoder = JSONEncoder()
    encoder.outputFormatting = [.sortedKeys, .withoutEscapingSlashes]
    do {
      try handle.write(contentsOf: encoder.encode(result) + Data([10]))
      try handle.synchronize()
      try handle.close()
      closed = true
    } catch { throw Failure.write }
    try Task.checkCancellation()
    // 文件名冲突或通信中断均保留已有文件，不留下不完整的正式导出。
    #if os(macOS)
      let status = renamex_np(temp.path, file.path, UInt32(RENAME_EXCL))
    #else
      let status = link(temp.path, file.path)
    #endif
    if status != 0 { throw errno == EEXIST ? Failure.exists : Failure.write }
    return Summary(
      count: result.counts.values.reduce(0, +),
      labels: (result.counts["market_label"] ?? 0) + (result.threeMinuteMature ?? 0) + (result.fifteenMinuteMature ?? 0), fills: result.counts["fill"] ?? 0, cutoff: result.cutoffUtcMs,
      sessions: result.sessionCount ?? 1)
  }
}
