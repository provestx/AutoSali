import Foundation

public struct RunDiagnostic: Decodable, Sendable, Equatable {
  public let faultStage, faultKind, faultEndpoint, faultRequestId: String
  public let faultCheck, faultCode: String?
  public let faultHTTP, faultRecovered: Int?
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
  private static let checks = [
    "account_uid": "模拟账户 UID 未核实",
    "account_type": "模拟账户类型与身份关系不符",
    "account_mode": "未核实合约模式",
    "position_mode": "未核实单向持仓",
    "auto_loan": "未核实自动借币已关闭",
    "copy_role": "未核实普通用户角色",
    "asset_currency": "余额币种缺失或重复",
    "asset_time": "账户或币种时间无效",
    "asset_debt": "存在负债、利息或负余额",
    "asset_busy": "其他币种存在冻结、占用或持仓风险",
    "asset_unverified": "其他币种的余额或占用信息不足",
    "usdt_missing": "缺少 USDT 余额记录",
    "usdt_equity": "未核实正数 USDT 权益",
    "usdt_available": "未核实 USDT 可用余额",
  ]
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
    "ORDERS": "trade/orders-pending",
    "ALGOS": "trade/orders-algo-pending",
    "ALGO": "trade/order-algo",
    "FILLS": "trade/fills",
    "PLACE": "提交委托",
    "CANCEL": "撤单",
    "LOCAL": "本机",
  ]
  var valid: Bool {
    Self.stages[faultStage] != nil && Self.issues[faultKind] != nil
      && Self.endpoints[faultEndpoint] != nil
      && faultRequestId.range(of: #"\A[0-9a-f]{32}\z"#, options: .regularExpression) != nil
      && (faultCode.map { $0.range(of: #"\A[0-9]{5}\z"#, options: .regularExpression) != nil }
        ?? true)
      && (faultHTTP.map { (100...599).contains($0) } ?? true)
      && (faultCheck.map { Self.checks[$0] != nil } ?? true)
      && faultFirst > 0 && faultLast > 0 && faultCount > 0
  }
  public var summary: String {
    let stage = Self.stages[faultStage] ?? "未知阶段"
    let issue = faultCheck.flatMap { Self.checks[$0] } ?? Self.issues[faultKind] ?? "未知原因"
    let endpoint = Self.endpoints[faultEndpoint] ?? "未知接口"
    return [stage, issue, endpoint, faultHTTP.map { "HTTP \($0)" }, faultCode.map { "OKX " + $0 }]
      .compactMap { $0 }.joined(separator: " · ")
  }
  public var timeline: String {
    let start = DemoSessionStatus.beijingTime(faultFirst)
    let end = DemoSessionStatus.beijingTime(faultLast)
    let recovered = faultRecovered.map { " · 只读恢复 " + DemoSessionStatus.beijingTime($0) } ?? ""
    return "北京 首次 " + start + " · 最近 " + end + " · \(faultCount) 次" + recovered + " · 本机编号 "
      + faultRequestId
  }
}
