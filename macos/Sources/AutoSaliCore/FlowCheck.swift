import Foundation

/// 只报告签名原件、配套策略和本机算子。没有选择、启动或交易能力。
public struct FlowCheck: Decodable, Sendable, Equatable {
  public let version, commit, strategy, manifest: String
  public let operators: Bool

  private struct Reply: Decodable {
    let ok: Bool
    let flow: FlowCheck?
    let kind, message: String?
  }

  private struct Install: Encodable {
    let op = "installFlowOperators"
    let confirmed = true
    let commit, manifest: String
  }

  private static func hint(_ reply: Reply) -> String {
    if reply.message == SnapshotIssue.window.rawValue { return SnapshotIssue.window.rawValue }
    switch reply.kind {
    case "flowAuth": return "请核对本机对 ProvMO 私仓的只读授权。"
    case "flowRate": return "GitHub 请求受限，请稍后重新核验。"
    case "flowTLS": return "无法核实 GitHub 安全连接，请检查系统时间与证书。"
    case "flowNetwork": return "无法读取 GitHub，请检查网络后重新核验。"
    case "flowUnavailable": return "请从原入口打开本机管理窗口并重新核验。"
    case "flowBusy": return "配对核验或安装正在进行，请稍后重试。"
    case "flowTimeout": return "等待配对操作超过 120 秒，请重新核验本机状态。"
    case "flowChanged": return "候选版本或确认状态已变化，请重新核验。"
    case "flowRevoked": return "该版本或原件已撤销，请等待新的签名版本。"
    case "flowSource": return "未核实 ProvMO 签名主线和配对清单，请检查正式发布状态。"
    case "flowContent": return "配对原件或本机策略核验未通过，请核对完整性和兼容性。"
    case "flowOperators": return "本机算子校验失败，请核对安装目录与文件完整性。"
    default: return "未能核实结果，请检查本机后台版本和目录权限后重新核验。"
    }
  }

  static func load(
    installing item: FlowCheck?, exchange: @escaping @Sendable (Data) throws -> Data
  ) async throws -> FlowCheck {
    try await Task.detached(priority: .utility) {
      let request: Data
      if let item {
        guard !item.operators else { throw ClientError.mismatch }
        var body = try JSONEncoder().encode(Install(commit: item.commit, manifest: item.manifest))
        body.append(10)
        request = body
      } else {
        request = Data("{\"op\":\"checkFlow\"}\n".utf8)
      }
      let data = try exchange(request)
      guard data.count <= 2048,
        let reply = try? JSONDecoder().decode(Reply.self, from: data)
      else { throw ClientError.mismatch }
      guard reply.ok else { throw ClientError.rejected(hint(reply)) }
      let version = #"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}"#
      func valid(_ text: String, _ pattern: String) -> Bool {
        text.range(of: #"\A"# + pattern + #"\z"#, options: .regularExpression) != nil
      }
      guard let flow = reply.flow, reply.kind == nil, reply.message == nil,
        valid(flow.version, version), valid(flow.strategy, "[a-z][a-z0-9-]{0,39} " + version),
        valid(flow.commit, "[0-9a-f]{40}"), valid(flow.manifest, "[0-9a-f]{64}")
      else { throw ClientError.mismatch }
      if let item {
        guard flow.operators, flow.commit == item.commit, flow.manifest == item.manifest,
          flow.version == item.version, flow.strategy == item.strategy
        else { throw ClientError.mismatch }
      }
      return flow
    }.value
  }
}
