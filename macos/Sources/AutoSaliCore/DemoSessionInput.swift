import Foundation

/// 只属于当前向导。不可用作快照、设置或诊断，专户身份交给后台核实。
public struct DemoSessionInput: Sendable, CustomStringConvertible, CustomReflectable {
  public var uid = ""
  public var key = ""
  public var secret = ""
  public var passphrase = ""
  public var acknowledged = false

  public init() {}

  public var description: String { "模拟盘凭据（已隐藏）" }
  public var customMirror: Mirror { Mirror(self, children: [:]) }

  /// 与 DemoKeys 保持一致。拒绝不可打印字符及首尾空格，避免静默修改口令。
  public var issue: String? {
    if !uid.isEmpty
      && (uid.utf8.count > 32 || uid.first == "0"
        || !uid.utf8.allSatisfy({ (48...57).contains($0) }))
    {
      return "请核对模拟子账户 UID，应为不以 0 开头的数字。"
    }
    for (name, value) in [("API Key", key), ("Secret Key", secret), ("Passphrase", passphrase)]
    where !value.isEmpty {
      if value.first == " " || value.last == " " || value.utf8.count > 512
        || !value.utf8.allSatisfy({ (32...126).contains($0) })
      {
        return "请检查 " + name + " 的长度、首尾空格及非英文字符。"
      }
    }
    if uid.isEmpty || key.isEmpty || secret.isEmpty || passphrase.isEmpty {
      return "请填完四项，口令为创建模拟 API 时设置的 Passphrase。"
    }
    return acknowledged ? nil : "请确认凭据来自欧易模拟交易。"
  }

  /// 提交后立即清空表单，失败或取消后也不回填。
  public mutating func take() -> Self? {
    guard issue == nil else { return nil }
    defer { self = Self() }
    return self
  }
}
