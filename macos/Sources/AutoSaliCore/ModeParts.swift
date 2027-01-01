import Foundation

public struct ModeParts: Decodable, Sendable {
  public struct Option: Decodable, Sendable, Identifiable {
    public let pin, role, label: String
    public var id: String { pin }
  }

  public let scope, mode: String
  public let generation, seats: Int
  public let canRollback: Bool
  public let current: [String]
  public let options: [Option]

  struct Request: Encodable, Sendable {
    let op = "modeParts"
    let mode, action: String
    let generation, seats: Int?
    let pins: [String]?
    let confirmed: Bool?
  }

  struct Reply: Decodable {
    let ok: Bool
    let parts: ModeParts?
  }

  static func load(_ request: Request, exchange: @escaping @Sendable (Data) throws -> Data)
    async throws -> ModeParts
  {
    try await Task.detached(priority: .utility) {
      var bytes = try JSONEncoder().encode(request)
      bytes.append(10)
      let reply = try JSONDecoder().decode(Reply.self, from: exchange(bytes))
      guard reply.ok, let p = reply.parts else {
        throw ClientError.rejected("目录、周期或空场条件未通过核验。请刷新后重试。")
      }
      func valid(_ pin: String) -> Bool {
        pin.utf8.count == 64 && pin.utf8.allSatisfy { (48...57).contains($0) || (97...102).contains($0) }
      }
      guard p.scope == "offline", p.mode == request.mode, p.generation >= 0,
        (1...5).contains(p.seats), p.current.isEmpty || p.current.count == 3,
        p.current.allSatisfy(valid), p.options.count <= 256,
        p.options.allSatisfy({ valid($0.pin) && ["model","weights","strategy"].contains($0.role)
          && $0.label.count <= 96 }),
        request.action != "apply" || (p.current == request.pins && p.seats == request.seats)
      else { throw ClientError.mismatch }
      return p
    }.value
  }
}
