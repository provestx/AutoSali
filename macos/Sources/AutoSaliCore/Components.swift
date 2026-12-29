import Foundation

/// 客户端只提交本次核对的目录令牌和内容摘要，不从发布包接收地址、命令或文件路径。
public struct ModelCatalog: Decodable, Sendable {
  public struct Row: Decodable, Sendable, Identifiable, Equatable {
    public let version, digest, commit: String
    public let bytes: Int
    public let installed, damaged, legacy: Bool
    public let horizons: [Int]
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

  public func request(for row: Row) -> UpdateRequest? {
    guard rows.contains(row), row.reason == nil, (issue == nil || row.legacy),
      row.horizons.sorted() == [180, 86400], row.bytes > 0,
      [token, row.digest].allSatisfy({ validHex($0, count: 64) }), validHex(row.commit, count: 40)
    else { return nil }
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
