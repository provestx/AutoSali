import Foundation

/// 本机展示项没有提交号。安装和切换使用签名来源的结果。
public struct FlowCheck: Decodable, Sendable, Equatable {
  public var name: String { "ProvMO " + version }

  public enum Lookup: Sendable {
    case local(String), installed, selected(String), before(String)
  }
  private struct Read: Encodable {
    let op = "checkFlow"
    let lookup, version: String
  }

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
    case "flowMissing": return "未找到可用的已安装版本。可检查更新后再安装。"
    case "flowAuth": return "请核对本机对 ProvMO 私仓的只读授权。"
    case "flowRate": return "GitHub 请求受限，请稍后重新核验。"
    case "flowTLS": return "无法核实 GitHub 安全连接，请检查系统时间与证书。"
    case "flowNetwork": return "无法读取 GitHub，请检查网络后重新核验。"
    case "flowUnavailable": return "请从原入口打开本机管理窗口并重新核验。"
    case "flowBusy": return "正在检查或安装模型，请稍后再试。"
    case "flowTimeout": return "操作超时，请重新检查。"
    case "flowChanged": return "候选版本或确认状态已变化，请重新核验。"
    case "flowRevoked": return "该版本或原件已撤销，请等待新的签名版本。"
    case "flowSource": return "无法验证 ProvMO 的签名和文件清单。"
    case "flowContent": return "模型或策略验证失败，请检查安装文件。"
    case "flowOperators": return "运行组件验证失败，请检查安装文件。"
    default: return "未能核实结果，请检查本机后台版本和目录权限后重新核验。"
    }
  }

  static func load(
    installing item: FlowCheck?, lookup: Lookup? = nil, exchange: @escaping @Sendable (Data) throws -> Data
  ) async throws -> FlowCheck {
    try await Task.detached(priority: .utility) {
      let request: Data
      if let item {
        guard !item.operators else { throw ClientError.mismatch }
        var body = try JSONEncoder().encode(Install(commit: item.commit, manifest: item.manifest))
        body.append(10)
        request = body
      } else if let lookup {
        let read: Read
        switch lookup {
        case .local(let version): read = Read(lookup: "local", version: version)
        case .installed: read = Read(lookup: "installed", version: "")
        case .selected(let version): read = Read(lookup: "selected", version: version)
        case .before(let version): read = Read(lookup: "before", version: version)
        }
        var body = try JSONEncoder().encode(read)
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
      let local: Bool
      if case .local = lookup, item == nil { local = true } else { local = false }
      guard let flow = reply.flow, reply.kind == nil, reply.message == nil,
        valid(flow.version, version), valid(flow.strategy, "[a-z][a-z0-9-]{0,39} " + version),
        (local ? flow.commit.isEmpty : valid(flow.commit, "[0-9a-f]{40}")), valid(flow.manifest, "[0-9a-f]{64}")
      else { throw ClientError.mismatch }
      if let item {
        guard flow.operators, flow.commit == item.commit, flow.manifest == item.manifest,
          flow.version == item.version, flow.strategy == item.strategy
        else { throw ClientError.mismatch }
      }
      if let lookup {
        guard flow.operators else { throw ClientError.mismatch }
        switch lookup {
        case .local(let value):
          guard value.isEmpty || flow.version == value else { throw ClientError.mismatch }
        case .selected(let value): guard flow.version == value else { throw ClientError.mismatch }
        case .before(let value):
          guard flow.version.compare(value, options: .numeric) == .orderedAscending else {
            throw ClientError.mismatch
          }
        case .installed: break
        }
      }
      return flow
    }.value
  }
}
