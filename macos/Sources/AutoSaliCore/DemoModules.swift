import Foundation

public struct ModuleChoice: Codable, Sendable, Equatable {
  public let module, policy, engine, grant: String
  public let `protocol`: String
  public var budget: String
  public var directional: Bool { engine == "directional.v1" }
  public var cash: Bool { budget == DemoSessionStatus.cashContract }
  var valid: Bool {
    self.protocol == "1.0.0" && (directional || engine == "relative.v1")
      && (budget == "strategy.default" || (directional && cash))
      && [module, policy, grant].allSatisfy { validHex($0, count: 64) }
  }
}

public struct DemoModules: Decodable, Sendable {
  public struct Option: Decodable, Sendable, Equatable, Identifiable {
    public let label: String
    public let choice: ModuleChoice
    public let limit, bps: Int
    public let cash: Bool
    public var id: String { choice.module }
    public var minimum: Int { choice.directional ? 1 : 2 }
  }
  public let generation: Int
  public let active, prior: String
  public let canRollback: Bool
  public let options: [Option]
  struct Request: Encodable, Sendable {
    let op = "demoModules"
    let version, manifest, action: String
    let generation: Int?
    let key: String?
    let confirmed: Bool?
  }
  struct Reply: Decodable {
    let ok: Bool
    let modules: DemoModules?
    let message: String?
  }
  static func load(_ request: Request, exchange: @escaping @Sendable (Data) throws -> Data)
    async throws -> DemoModules
  {
    try await Task.detached(priority: .utility) {
      var bytes = try JSONEncoder().encode(request)
      bytes.append(10)
      let reply = try JSONDecoder().decode(Reply.self, from: exchange(bytes))
      guard reply.ok, let p = reply.modules else {
        let known = ["正式策略目录尚未签发独立模块","模型发行方尚未授权独立策略","没有此模型的唯一模拟授权"]
        throw ClientError.rejected(known.first(where: { $0 == reply.message }) ?? "策略目录或空场状态未核实，请重新检查。")
      }
      guard p.generation >= 0, p.options.count <= 128,
        [p.active,p.prior].allSatisfy({ $0.isEmpty || validHex($0, count: 64) }),
        Set(p.options.map(\.id)).count == p.options.count,
        p.options.allSatisfy({ $0.choice.valid && !$0.choice.cash && (!$0.cash || $0.choice.directional)
          && ($0.minimum...5).contains($0.limit) && (1...400).contains($0.bps)
          && $0.label.range(of: #"\A[a-z][a-z0-9-]{0,39} [0-9]+\.[0-9]+\.[0-9]+\z"#, options: .regularExpression) != nil }),
        request.confirmed == nil || (p.active == request.key && p.generation == (request.generation ?? -1) + 1)
      else { throw ClientError.mismatch }
      return p
    }.value
  }
}
