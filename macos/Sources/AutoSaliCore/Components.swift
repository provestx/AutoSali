import Foundation

/// 客户端只提交本次核对的目录令牌和内容摘要，不从发布包接收地址、命令或文件路径。
public struct ModelCatalog: Decodable, Sendable {
  public struct Row: Decodable, Sendable, Identifiable, Equatable {
    public let version, digest, commit: String
    public let bytes: Int
    public let installed, damaged, legacy: Bool
    public let horizons: [Int]
    public let schema: String?
    public let observation: Int?
    public let observationHorizons, offlineHorizons: [Int]?

    public static func period(_ seconds: Int) -> String {
      if seconds == 86_400 { return "24 小时" }
      return seconds >= 60 && seconds % 60 == 0 ? "\(seconds / 60) 分钟" : "\(seconds) 秒"
    }

    public var periodSummary: String {
      horizons.map { value in
        let suffix = offlineHorizons?.contains(value) == true ? "（离线）" : ""
        return Self.period(value) + suffix
      }.joined(separator: " · ")
    }
    public let lookbacks: [Int]?
    public let reason, runtime, minProtocol, beforeProtocol: String?
    public let inputs, outputs: [[String]]?
    public var id: String { digest }

    /// 保留发布目录中的时效顺序。旧目录缺少输入输出时不推测模型能力。
    public var horizonSummary: String? {
      guard !horizons.isEmpty, let inputs, let outputs, let lookbacks,
        lookbacks.count == horizons.count, inputs.count == horizons.count,
        outputs.count == horizons.count
      else { return nil }
      var lines: [String] = []
      for (i, seconds) in horizons.enumerated() {
        let label = seconds == 86_400 ? "24 小时" : "\(seconds) 秒"
        let features = inputs[i].joined(separator: "、")
        let predictions = outputs[i].joined(separator: "、")
        lines.append("\(label) · 取 \(lookbacks[i]) 根 · \(features) → \(predictions)")
      }
      return lines.joined(separator: "\n")
    }
  }
  public struct Capabilities: Decodable, Sendable {
    public let observation, offline, hourly: [Int]
  }
  public let capabilities: Capabilities?
  public let token, `protocol`: String
  public let revision: Int?
  public let selected, componentSelected, previous, issue: String?
  public let rows: [Row]
  public var current: Row? { rows.first { $0.digest == selected && $0.installed && !$0.damaged } }

  public var withdrawal: UpdateRequest? {
    guard let key = componentSelected, key == selected,
      validHex(key, count: 64), validHex(token, count: 64) else { return nil }
    var request = UpdateRequest(op: "withdrawComponent", channel: .model)
    request.token = token
    request.digest = key
    return request
  }

  private func accepts(_ row: Row) -> Bool {
    guard rows.contains(row), row.reason == nil, (issue == nil || row.legacy), row.bytes > 0,
      [token, row.digest].allSatisfy({ validHex($0, count: 64) }), validHex(row.commit, count: 40)
    else { return false }
    if row.schema == nil || row.schema == "provmo.heads.v1" {
      return row.horizons.sorted() == [180, 86400]
    }
    if row.schema == "provmo.forecast.v1" {
      guard !row.legacy, componentVersion(row.minProtocol) == [1, 2, 0],
        let upper = componentVersion(row.beforeProtocol), [1, 2, 0].lexicographicallyPrecedes(upper),
        ["linear-ppm.v1", "standardized-linear-ppm.v1"].contains(row.runtime ?? ""), row.observationHorizons == [],
        row.offlineHorizons == row.horizons, row.horizonSummary != nil else { return false }
      return (1...8).contains(row.horizons.count) && Set(row.horizons).count == row.horizons.count
        && row.horizons.allSatisfy { (60...86400).contains($0) && $0 % 60 == 0 }
    }
    guard !row.legacy, row.schema == "provmo.heads.v2", let capabilities,
      let current = componentVersion(self.protocol), let lower = componentVersion(row.minProtocol),
      let upper = componentVersion(row.beforeProtocol), !lower.lexicographicallyPrecedes([1, 1, 0]),
      !current.lexicographicallyPrecedes(lower), current.lexicographicallyPrecedes(upper),
      let chosen = row.observation, let observed = row.observationHorizons,
      observed.contains(chosen), observed == row.horizons.filter(capabilities.observation.contains),
      row.offlineHorizons == row.horizons.filter(capabilities.offline.contains),
      row.horizonSummary != nil else { return false }
    let all = capabilities.observation + capabilities.offline + capabilities.hourly
    return Set(all).count == all.count && Set(row.horizons).count == row.horizons.count
      && row.horizons.allSatisfy { $0 > 0 && $0 % 60 == 0 && all.contains($0) }
  }

  public func changingObservation(to seconds: Int) -> UpdateRequest? {
    guard let row = current, componentSelected == row.digest, accepts(row),
      row.schema == "provmo.heads.v2", row.observation != seconds,
      row.observationHorizons?.contains(seconds) == true else { return nil }
    var request = UpdateRequest(op: "selectComponent", channel: .model)
    request.token = token
    request.digest = row.digest
    request.horizonSeconds = seconds
    return request
  }

  public func request(for row: Row) -> UpdateRequest? {
    guard accepts(row) else { return nil }
    let op: String
    if row.installed && !row.damaged {
      guard row.digest != selected else { return nil }
      op = row.digest == previous ? "rollbackComponent" : "selectComponent"
    } else {
      guard !row.legacy else { return nil }
      op = "installComponent"
    }
    var request = UpdateRequest(op: op, channel: .model)
    request.token = token
    request.digest = row.digest
    return request
  }
}

func validHex(_ text: String, count: Int) -> Bool {
  text.utf8.count == count && text.allSatisfy { "0123456789abcdef".contains($0) }
}

func componentVersion(_ value: String?) -> [Int]? {
  guard let value,
    value.range(of: #"\A(0|[1-9][0-9]{0,5})(\.(0|[1-9][0-9]{0,5})){2}\z"#,
      options: .regularExpression) != nil else { return nil }
  return value.split(separator: ".").compactMap { Int($0) }
}
