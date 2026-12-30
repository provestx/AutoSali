import Foundation

/// 只显示固定原因。不记录解码器正文、路径里的任意键、后台消息或账户字段值。
public enum SnapshotIssue: String, Error, Sendable {
  case identity = "请核对本机目录权限和窗口身份"
  case window = "窗口与当前后台不匹配，请从原入口重新打开"
  case timeout = "本机后台响应超时"
  case unavailable = "未能读取本机后台"
  case oversized = "后台快照超过安全上限"
  case rejected = "后台拒绝读取快照"
  case format = "后台快照格式不兼容"
  case accountFormat = "账户快照格式不兼容"
  case marketFormat = "行情与预测快照格式不兼容"
  case sessionFormat = "会话快照格式不兼容"
  case validation = "后台快照安全校验未通过"
  case market = "行情或演练校验未通过"
  case session = "模拟会话安全校验未通过"
  case stale = "快照时间失效，请核对本机时钟"

  static func decoding(_ error: DecodingError) -> Self {
    let context: DecodingError.Context
    switch error {
    case .keyNotFound(_, let value), .typeMismatch(_, let value),
         .valueNotFound(_, let value), .dataCorrupted(let value):
      context = value
    @unknown default: return .format
    }
    let path = context.codingPath.map(\.stringValue)
    guard path.starts(with: ["data", "demo"]) else { return .format }
    switch path.dropFirst(2).first {
    case "account", "bills", "change", "series", "portfolio": return .accountFormat
    case "fifteenRows", "fifteenPoint", "fifteenOutcome", "resident": return .marketFormat
    default: return .sessionFormat
    }
  }
}

/// 显示副本与操作权限分离。旧记录可查看，但不能用于确认或恢复会话。
public struct SnapshotConnection: Sendable {
  public private(set) var snapshot: Snapshot?
  public private(set) var connected = false
  public private(set) var replacedWindow = false
  public private(set) var issue: SnapshotIssue?
  public var demo = DemoSessionControls()

  public init(archive: Snapshot? = nil) { snapshot = archive }

  public var summary: String {
    if connected { return "本机后台已连接" }
    return (issue?.rawValue ?? "正在连接本机后台") + " · 模拟盘操作已停用"
  }

  public mutating func receive(_ value: Snapshot, at now: Int) {
    // 随包演练快照无会话时点。模拟会话与 current(at:) 共用 20 秒新鲜度。
    if value.demo != nil && !DemoSessionControls.isFresh(value.at, at: now) {
      disconnect(.stale)
      return
    }
    snapshot = value
    demo.receive(value.demo, at: value.at)
    issue = nil
    replacedWindow = false
    connected = true
  }

  public mutating func disconnect(_ reason: SnapshotIssue) {
    connected = false
    // 后续超时不能抹掉窗口失配证据，只有通过整包核验才能恢复。
    if reason == .window { replacedWindow = true }
    issue = replacedWindow ? .window : reason
    demo.receive(nil, at: 0)
  }

  public func refreshSeconds(urgent: Bool, visible: Bool) -> Int {
    if !connected { return 2 }
    if urgent { return 1 }
    return visible ? 3 : 10
  }
}
