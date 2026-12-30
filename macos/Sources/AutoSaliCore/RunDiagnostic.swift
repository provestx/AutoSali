import Foundation

public struct RunDiagnostic: Decodable, Sendable, Equatable {
  public let faultStage, faultKind, faultEndpoint, faultRequestId: String
  public let faultCheck, faultCode: String?
  public let faultBillType, faultBillSubType: String?
  public let faultHTTP, faultRecovered, faultRetryAt: Int?
  public let faultFirst, faultLast, faultCount: Int
  public let faultPending: Bool
  private static let stages = [
    "connect": "连接核验",
    "control": "执行权检查",
    "account": "账户快照",
    "receipt": "回执核对",
    "risk": "风险复核",
    "protect": "持仓与保护",
    "market": "行情扫描",
    "submit": "委托提交",
    "model": "模型评估",
    "bills": "账单同步",
    "session": "会话控制",
    "recheck": "只读复核",
    "database": "账本写入",
    "unknown": "未知阶段",
  ]
  private static let issues = [
    "network": "网络中断或服务不可用",
    "timeout": "请求超时",
    "rate_limit": "请求限频",
    "clock": "时钟偏差或校时失败",
    "protocol": "响应解析失败",
    "validation": "数据校验失败",
    "account": "账户配置核验失败",
    "balance": "资金核验失败",
    "unknown": "未知原因",
    "permission": "权限不足",
    "authentication": "认证失败",
    "ip": "访问白名单不符",
    "environment": "模拟环境不符",
    "redirect": "拒绝重定向",
    "rejected": "委托被拒",
    "not_found": "暂未查到委托",
    "duplicate": "委托号已存在",
    "paused": "执行已暂停",
    "database": "数据库异常",
    "control": "执行权丢失",
    "model": "模型不可用",
    "three_model": "三分钟模型未核实",
    "keychain": "钥匙串不可用",
    "missing": "配置缺失",
  ]
  public let instId: String?
  public let faultRttMs, faultOffsetMs, faultSampleAgeMs: Int?
  static let entryChecks = [
    "entry_expired": "报价或入场时限已过",
    "entry_catalog": "本币合约资格已变化",
    "entry_leverage": "本币逐仓杠杆未核实",
    "entry_lot": "本币张数或价格步长不符",
    "entry_spec": "本币规格或杠杆已变化",
    "entry_exchange": "本币超出交易所数量上限",
    "entry_target": "本笔超过最新目标额度",
    "entry_gross_cap": "本笔超过最新组合名义额度",
    "entry_seat_gross": "本笔超过按最新权益均分的单席名义额度",
    "entry_total_gross": "本笔与原仓预占合计超过最新组合名义额度",
    "entry_symbol_gross": "本笔超过最新单币名义上限",
    "entry_risk_cap": "本笔超过最新损失预算",
    "entry_margin_cap": "本笔超过最新保证金额度",
    "entry_available": "可用资金不足以覆盖本笔及预留",
    "held_risk_cap": "原仓已达风险边界，先复核原仓",
    "held_strategy_profit": "原仓触及止盈线，优先退出",
    "held_strategy_stop": "原仓触及止损线，优先退出",
    "held_stop": "原仓已触及保护线，优先退出",
    "held_stale": "原仓已到复评时刻，先复评",
    "held_pending_order": "原委托尚未核清",
    "held_position_set": "实际持仓币种与原账本不符",
    "held_open_orders": "提交前发现普通挂单",
    "held_protection_count": "原仓保护单数量不符",
    "held_seat_cap": "持仓席位与授权不符",
    "held_leg_issue": "原仓归属或退出状态异常",
    "held_position_size": "原仓净数量变化",
    "held_entry_price": "原仓均价变化",
    "held_protection": "原仓保护归属、方向、价格或数量不符",
    "held_snapshot": "提交前账户快照字段未核实",
    "held_inventory": "提交前原仓风控数据未核实",
    "entry_intent": "提交报文或截止时刻与核准意图不符",
    "entry_paused": "已暂停或进入收尾",
    "entry_market_read": "本币合约或杠杆读取暂不可用",
    "entry_account_read": "账户只读核验暂未完成",
    "entry_unverified": "提交前只读检查未完成",
  ]
  private static let checks = entryChecks.merging([
    "algo_insttype": "保护单 instType 字段无效",
    "algo_instid": "保护单 instId 字段无效",
    "algo_algoid": "保护单 algoId 字段无效",
    "algo_algoclordid": "保护单 algoClOrdId 字段无效",
    "algo_tdmode": "保护单 tdMode 字段无效",
    "algo_posside": "保护单 posSide 字段无效",
    "algo_side": "保护单 side 字段无效",
    "algo_ordtype": "保护单 ordType 字段无效",
    "algo_reduceonly": "保护单 reduceOnly 字段无效",
    "algo_state": "保护单 state 字段无效",
    "algo_sltriggerpxtype": "保护单 slTriggerPxType 字段无效",
    "algo_sltriggerpx": "保护单 slTriggerPx 字段无效",
    "algo_slordpx": "保护单 slOrdPx 字段无效",
    "algo_sz": "保护单 sz 字段无效",
    "algo_closefraction": "保护单 closeFraction 字段无效",
    "algo_tptriggerpx": "保护单 tpTriggerPx 字段无效",
    "algo_ctime": "保护单 cTime 字段无效",
    "algo_utime": "保护单 uTime 字段无效",
    "algo_rows": "保护单列表结构异常",
    "algo_page": "保护单分页记录冲突",
    "algo_cursor": "保护单分页游标重复",
    "algo_conflict": "保护单跨类型结果不一致",
    "algo_expired": "原仓已到复评时刻或触及退出线，保持暂停",
    "history_stop_missing": "原保护单详情暂缺，等待只读复查",
    "history_stop_rows": "原保护单详情不唯一或格式异常",
    "history_canceled": "保护单已撤销，不能据此认定平仓",
    "history_failed": "保护单触发失败或部分失败，须核实退出成交",
    "history_pending": "保护单未完全触发，继续只读核对",
    "history_state": "保护单 state 未知",
    "history_failcode": "保护单 failCode 与已生效状态矛盾",
    "history_trigger": "保护单 triggerTime 无效或超出持仓时段",
    "history_price": "保护单 slTriggerPx 与原保护价不符",
    "history_size": "保护单 actualSz 与原仓数量不符",
    "history_children": "保护单 ordIdList 缺失、拆单或编号无效",
    "history_child_conflict": "保护单 ordId 与 ordIdList 冲突",
    "history_used": "平仓子单 ordId 已被其他委托使用",
    "history_order_missing": "平仓子单详情暂缺，等待只读复查",
    "history_order_rows": "平仓子单详情不唯一或格式异常",
    "history_parent": "平仓子单 algoId 无法反向核对原保护单",
    "history_client": "平仓子单 algoClOrdId 与原编号不符",
    "history_order_sz": "平仓子单 sz 与原仓不符",
    "history_filled": "平仓子单 accFillSz 与原仓不符",
    "history_updated": "平仓子单 uTime 与触发时间不符",
    "history_fills_missing": "平仓子单逐笔成交暂缺，等待只读复查",
    "history_fill_order": "成交 instId 或 ordId 与子单不符",
    "history_trade": "成交 tradeId 无效或重复",
    "history_fill_side": "成交 side 与平仓方向不符",
    "history_fill_client": "成交 clOrdId 与平仓子单不符",
    "history_fill_time": "成交 fillTime 超出触发与子单完成区间",
    "history_fill_size": "成交 fillSz 无效",
    "history_total": "逐笔成交数量之和与原仓不符",
    "history_net": "原持仓净数量无效",
    "history_stop_insttype": "历史保护单 instType 未核实",
    "history_stop_instid": "历史保护单 instId 未核实",
    "history_stop_tdmode": "历史保护单 tdMode 未核实",
    "history_stop_posside": "历史保护单 posSide 未核实",
    "history_stop_side": "历史保护单 side 未核实",
    "history_stop_reduceonly": "历史保护单 reduceOnly 未核实",
    "history_stop_ordtype": "历史保护单 ordType 未核实",
    "history_stop_algoclordid": "历史保护单 algoClOrdId 未核实",
    "history_stop_actualside": "历史保护单 actualSide 未核实",
    "history_stop_sltriggerpxtype": "历史保护单 slTriggerPxType 未核实",
    "history_stop_slordpx": "历史保护单 slOrdPx 未核实",
    "history_order_insttype": "平仓子单 instType 未核实",
    "history_order_instid": "平仓子单 instId 未核实",
    "history_order_tdmode": "平仓子单 tdMode 未核实",
    "history_order_posside": "平仓子单 posSide 未核实",
    "history_order_side": "平仓子单 side 未核实",
    "history_order_reduceonly": "平仓子单 reduceOnly 未核实",
    "history_order_ordtype": "平仓子单 ordType 未核实",
    "history_order_ordid": "平仓子单 ordId 未核实",
    "history_order_state": "平仓子单 state 未核实",
    "algo_evidence": "原仓回执或保护证据发生变化，保持暂停",
    "account_restricted": "模拟专户或持仓受限，须手动复核",
    "engine_upgrade": "欧易策略引擎升级中",
    "clock_rtt": "校时往返超过两秒，暂不使用此样本",
    "clock_expired": "校时样本已过期，需重新校时",
    "clock_window": "交易所时间超出签名窗口",
    "clock_offset": "服务器与本机时差超过一秒",
    "clock_consensus": "欧易校时样本不一致，等待重新采样",
    "clock_invalid": "校时响应时间戳无效",
    "clock_jump": "本机时钟发生跳变",
    "clock_auth": "交易所拒绝请求时间戳",
    "public_catalog": "公开合约清单无效",
    "public_expired": "公开合约清单时效未通过",
    "bar_format": "分钟线或响应结构无效",
    "bar_sequence": "分钟线时间戳缺失或重复",
    "receipt_total": "逐笔成交量合计与 accFillSz 尚未对齐",
    "receipt_missing_stamp": "委托 uTime 尚未返回",
    "receipt_stamp": "委托 uTime 晚于本次核验时钟",
    "receipt_fill_time": "逐笔 fillTime 晚于本次核验时钟",
    "receipt_order": "委托归属、方向、状态或累计量不符",
    "receipt_regression": "委托 uTime 早于意图或累计量倒退",
    "receipt_identity": "逐笔成交归属、方向或费用币种不符",
    "receipt_trade": "逐笔成交时间、标识、限价或盈亏冲突",
    "receipt_position": "委托终态与净仓快照尚未对齐",
    "receipt_orders": "原委托仍在普通挂单快照中",
    "receipt_stops": "原仓已平，保护单快照尚未撤销",
    "bar_rollover": "取回分钟线时已跨分钟，原锚点失效",
    "bar_skew": "交易所时钟与本机偏差超过一秒",
    "bar_anchor": "交易所与本机不在同一根分钟线",
    "account_uid": "模拟账户 UID 未核实",
    "account_type": "模拟账户类型与身份关系不符",
    "account_mode": "未核实合约模式",
    "position_mode": "未核实单向持仓",
    "auto_loan": "未核实自动借币已关闭",
    "copy_role": "未核实普通用户角色",
    "asset_currency": "余额币种缺失或重复",
    "time_account_invalid": "账户 uTime 缺失或格式无效",
    "time_account_ahead": "账户 uTime 略超前，重新校时仍未确认",
    "time_account_future": "账户 uTime 超前超过一秒，请核对时钟",
    "time_usdt_invalid": "USDT uTime 缺失或格式无效",
    "time_usdt_ahead": "USDT uTime 略超前，重新校时仍未确认",
    "time_usdt_future": "USDT uTime 超前超过一秒，请核对时钟",
    "time_other_invalid": "其他币种 uTime 缺失或格式无效",
    "time_other_ahead": "其他币种 uTime 略超前，重新校时仍未确认",
    "time_other_future": "其他币种 uTime 超前超过一秒，请核对时钟",
    "recheck_auth": "原授权或策略无法核实，请手动复核",
    "recheck_book": "仓位、挂单或保护与原记录不一致，请核对专户",
    "recheck_risk": "组合风险超限，请核对保证金和仓位",
    "recheck_timeout": "只读复核超时，请检查网络后重新验证",
    "time_position_ahead": "持仓 uTime 略超前，重新校时仍未确认",
    "time_pending_ahead": "挂单或保护单时间略超前，重新校时仍未确认",
    "time_pending_future": "挂单或保护单时间超前超过一秒，请核对时钟",
    "time_position_future": "持仓 uTime 超前超过一秒，请核对时钟",
    "asset_time": "账户或币种时间无效",
    "asset_debt": "存在负债、利息或负余额",
    "asset_busy": "其他币种存在冻结、占用或持仓风险",
    "asset_unverified": "其他币种的余额或占用信息不足",
    "usdt_missing": "缺少 USDT 余额记录",
    "usdt_equity": "未核实正数 USDT 权益",
    "usdt_available": "未核实 USDT 可用余额",
    "bill_window": "begin/end 区间为空或顺序错误",
    "bill_history": "begin 超出近七天可查范围",
    "bill_future": "end 超前服务器校时超过一秒",
    "bill_clock": "server_ms 校时已过期",
    "bill_data": "data 记录结构异常",
    "bill_page": "data 超出每页 100 条",
    "bill_id": "data[].billId 格式异常",
    "bill_conflict": "data[].billId 重复且内容冲突",
    "bill_cursor": "after 翻页游标未向前推进",
    "bill_limit": "after 翻页达到时间或页数上限",
    "bill_currency": "data[].ccy 未核实为 USDT",
    "bill_timestamp": "data[].ts 时间戳格式异常",
    "bill_before": "data[].ts 早于本次查询起点",
    "bill_after": "data[].ts 晚于本次查询截止",
    "bill_kind": "data[].type/subType 组合未识别",
    "bill_product": "data[].instType 未核实为永续",
    "bill_symbol": "data[].instId 未核实为 USDT 永续",
    "bill_transfer": "data[].balChg 转账金额缺失或异常",
    "bill_sign": "data[].balChg 与转账方向冲突",
    "bill_route": "data[].from/to 与转账方向冲突",
    "bill_fee": "data[].fee 交易费缺失或异常",
    "bill_pnl": "data[].pnl 资金费缺失或异常",
    "bill_funding": "data[].pnl 与资金费方向冲突",
    "bill_source": "source 账单来源不匹配",
  ]) { existing, _ in existing }
  private static let endpoints = [
    "TIME": "public/time",
    "PUBLIC": "public/instruments",
    "ARCHIVE": "public/market-data-history",
    "CANDLES": "market/history-candles",
    "RECENT": "market/candles",
    "BOOK": "market/books",
    "TICKERS": "market/tickers",
    "MARK": "public/mark-price",
    "MARK_HISTORY": "market/history-mark-price-candles",
    "FUNDING": "public/funding-rate-history",
    "ANNOUNCEMENTS": "support/announcements",
    "CONFIG": "account/config",
    "BALANCE": "account/balance",
    "BILLS": "account/bills",
    "PRODUCTS": "account/instruments",
    "LEVERAGE": "account/leverage-info",
    "TIERS": "public/position-tiers",
    "FEES": "account/trade-fee",
    "POSITIONS": "account/positions",
    "ORDER": "trade/order",
    "HISTORY": "trade/orders-history",
    "ORDERS": "trade/orders-pending",
    "ALGOS": "trade/orders-algo-pending",
    "ALGO": "trade/order-algo",
    "FILLS": "trade/fills",
    "PLACE": "提交委托",
    "CANCEL": "撤单",
    "LOCAL": "本机",
  ]
  private static let billTypes: Set<String> = ["1", "2", "8", "unknown"]
  private static let billSubTypes: Set<String> = ["1", "2", "3", "4", "5", "6", "11", "12", "173", "174", "100", "101", "104", "105", "112", "113", "unknown"]
  var valid: Bool {
    if faultStage != "bills" && (faultBillType != nil || faultBillSubType != nil) { return false }
    if let value = faultBillType, !Self.billTypes.contains(value) { return false }
    if let value = faultBillSubType, !Self.billSubTypes.contains(value) { return false }
    return Self.stages[faultStage] != nil && Self.issues[faultKind] != nil
      && Self.endpoints[faultEndpoint] != nil
      && faultRequestId.range(of: #"\A[0-9a-f]{32}\z"#, options: .regularExpression) != nil
      && (faultCode.map { $0.range(of: #"\A[0-9]{1,5}(?:_[0-9]{1,4})?\z"#, options: .regularExpression) != nil }
        ?? true)
      && (faultHTTP.map { (100...599).contains($0) } ?? true)
      && (faultCheck.map { Self.checks[$0] != nil } ?? true)
      && (faultRetryAt.map { $0 > faultLast && $0 < 253402300800000 && faultStage == "bills" } ?? true)
      && faultFirst > 0 && faultLast > 0 && faultCount > 0
  }
  public var readStatus: String {
    if faultKind == "rate_limit" { return "限频等待" }
    if faultKind == "clock" || faultKind == "balance" { return "正在校时" }
    if faultCode == "51290" { return "策略引擎升级中" }
    return "连接波动"
  }
  public var interruptedRead: Bool {
    guard faultRecovered == nil, !["PLACE", "CANCEL"].contains(faultEndpoint),
      ["account", "connect", "recheck", "receipt", "protect", "market"].contains(faultStage)
    else { return false }
    if ["network", "timeout", "rate_limit"].contains(faultKind) { return true }
    return ["clock_rtt", "clock_expired", "clock_jump", "clock_consensus", "time_pending_ahead", "time_position_ahead",
      "time_account_ahead", "time_other_ahead", "time_usdt_ahead"].contains(faultCheck ?? "")
      && ["balance", "clock"].contains(faultKind)
  }
  public func critical(blocked: Bool) -> Bool {
    if interruptedRead { return false }
    if faultRecovered != nil { return false }
    if faultPending || ["permission","authentication","environment","ip","control","account","balance","redirect"].contains(faultKind) {
      return true
    }
    if faultStage == "bills", faultRetryAt != nil { return false }
    return blocked || faultStage == "protect" || faultStage == "receipt"
  }
  public func notice(ended: Bool) -> String {
    if faultRecovered != nil { return "已恢复 · " + (Self.stages[faultStage] ?? "只读核对") }
    if faultStage == "bills", let retry = faultRetryAt {
      if ended { return "本场账单未完整同步，费用与净转入未知" }
      return "账单暂未同步，费用与净转入未知 · 北京 " + ShanghaiClock.compact(retry) + " 起自动重试"
    }
    return summary
  }
  public var summary: String {
    let stage = Self.stages[faultStage] ?? "未知阶段"
    let issue: String
    if faultKind == "rejected" && !["PLACE", "CANCEL"].contains(faultEndpoint) {
      // 保留旧记录的原始分类，按交易所错误码解释读取失败。
      switch faultCode {
      case "51290": issue = "欧易策略引擎升级中"
      case "51054": issue = "请求超时"
      default: issue = "只读请求被拒"
      }
    } else {
      issue = faultCheck.flatMap { Self.checks[$0] } ?? Self.issues[faultKind] ?? "未知原因"
    }
    let endpoint = Self.endpoints[faultEndpoint] ?? "未知接口"
    var parts = [stage, issue, endpoint]
    if let instId, instId.range(of: #"\A[A-Z0-9]{1,40}-USDT-SWAP\z"#, options: .regularExpression) != nil { parts.insert(instId, at: 0) }
    if let ms = faultRttMs { parts.append("往返 \(ms) ms") }
    if let ms = faultOffsetMs { parts.append("偏差 \(ms) ms") }
    if let ms = faultSampleAgeMs { parts.append("样本年龄 \(ms) ms") }
    if let status = faultHTTP { parts.append("HTTP \(status)") }
    if let code = faultCode { parts.append("OKX " + code) }
    if faultStage == "bills", let check = faultCheck { parts.append(check) }
    if let value = faultBillType { parts.append("type " + value) }
    if let value = faultBillSubType { parts.append("subType " + value) }
    return parts.joined(separator: " · ")
  }
  public var timeline: String {
    let start = DemoSessionStatus.beijingTime(faultFirst)
    let end = DemoSessionStatus.beijingTime(faultLast)
    let recovered = faultRecovered.map { " · 只读恢复 " + DemoSessionStatus.beijingTime($0) } ?? ""
    return "北京 首次 " + start + " · 最近 " + end + " · \(faultCount) 次" + recovered + " · 本机编号 "
      + faultRequestId
  }
}

extension RunDiagnostic {
  // 运维审计重用同一白名单。日志即使被替换也不能带出任意诊断文本。
  static func auditFields(_ stage: String, _ kind: String, _ endpoint: String, _ check: String?) -> Bool {
    stages[stage] != nil && issues[kind] != nil && endpoints[endpoint] != nil
      && (check.map { checks[$0] != nil } ?? true)
  }
}
