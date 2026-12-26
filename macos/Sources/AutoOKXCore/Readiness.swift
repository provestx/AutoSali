import Foundation

public struct CheckItem: Decodable, Identifiable, Sendable {
  public let name, detail: String
  public let passed: Bool
  public var id: String { name }
}

public struct Observation: Decodable, Sendable {
  public let closeAt, selectedAt: Int
  public let ranks: [Ranking]

  public func current(at now: Int, marketAt: Int) -> Bool {
    let hour = 3_600_000
    return now > 0 && closeAt == now / hour * hour && selectedAt > 0
      && selectedAt <= marketAt && marketAt <= now && now - marketAt < 30_000
      && now - selectedAt < 6 * hour
  }
}

public struct Drill: Decodable, Sendable {
  public struct Leg: Decodable, Identifiable, Sendable {
    public let id, direction, requested, filled, protected, reduced, remaining: String
  }
  public let at: Int
  public let complete: Bool
  public let legs: [Leg]
}

extension Snapshot {
  public func validateObservations() throws {
    if let board {
      guard marketOnline, board.current(at: at, marketAt: marketAt), board.ranks.count == 30,
        Set(board.ranks.map(\.symbol)).count == 30,
        board.ranks.allSatisfy({ rank in
          marks[rank.symbol] != nil && (0...100).contains(rank.long)
            && (0...100).contains(rank.short) && (-1...1).contains(rank.side)
        })
      else { throw ClientError.mismatch }
    }
    if let checks, Set(checks.map(\.id)).count != checks.count { throw ClientError.mismatch }
    if let drill, drill.complete {
      guard drill.legs.count == 2, Set(drill.legs.map(\.direction)) == ["多", "空"],
        Set(drill.legs.map(\.id)).count == 2,
        drill.legs.allSatisfy({
          $0.requested == "100" && $0.filled == "60" && $0.protected == $0.filled
            && $0.reduced == $0.filled && $0.remaining == "0"
        })
      else { throw ClientError.mismatch }
    }
  }

  public func study(_ period: String, fallback: Snapshot?) -> Study? {
    studies.first { $0.period == period && !$0.cases.isEmpty }
      ?? fallback?.studies.first { $0.period == period }
  }
}
