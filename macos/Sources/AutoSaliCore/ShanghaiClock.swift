import Foundation

/// 仅用于本机界面，协议字段和机器导出仍用原始时间。
public enum ShanghaiClock {
  public static let zone = TimeZone(identifier: "Asia/Shanghai")!
  private static func formatter(_ pattern: String) -> DateFormatter {
    let result = DateFormatter()
    result.locale = Locale(identifier: "en_US_POSIX")
    result.calendar = Calendar(identifier: .gregorian)
    result.timeZone = zone
    result.dateFormat = pattern
    return result
  }

  private static let full = formatter("yyyy-MM-dd HH:mm:ss")
  private static let minute = formatter("MM-dd HH:mm")
  private static let seconds = formatter("MM-dd HH:mm:ss")
  private static let fileClock = formatter("yyyyMMdd-HHmmss")
  private static let ticks = formatter("HH:mm:ss")
  private static let days = formatter("MM-dd")

  public static func event(_ ms: Int) -> String {
    guard ms > 0 && ms < 253_402_300_800_000 else { return "时间待核实" }
    let date = Date(timeIntervalSince1970: Double(ms / 1000))
    return full.string(from: date) + String(format: ".%03d", ms % 1000)
  }
  public static func compact(_ ms: Int) -> String {
    guard ms > 0 && ms < 253_402_300_800_000 else { return "时间待核实" }
    return seconds.string(from: Date(timeIntervalSince1970: Double(ms / 1000)))
  }
  public static func short(_ date: Date) -> String { minute.string(from: date) }
  public static func timeline(_ date: Date) -> String { seconds.string(from: date) }
  public static func tick(_ date: Date) -> String { ticks.string(from: date) }
  public static func day(_ date: Date) -> String { days.string(from: date) }
  public static func filename(_ ms: Int) -> String {
    fileClock.string(from: Date(timeIntervalSince1970: Double(ms / 1000)))
  }
  public static func instant(_ raw: String) -> String {
    let iso = ISO8601DateFormatter()
    if let date = iso.date(from: raw) { return full.string(from: date) }
    iso.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    if let date = iso.date(from: raw) { return full.string(from: date) }
    if raw.range(of: #"\A[0-9]{4}-[0-9]{2}-[0-9]{2}\z"#, options: .regularExpression) != nil {
      return raw + "（仅日期）"
    }
    return "时间待核实"
  }
}
