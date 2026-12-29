import Foundation

public enum DemoEquityPeriod: Int, CaseIterable, Sendable {
  case minute = 1
  case five = 5
  case fifteen = 15
  case hour = 60
  case sixHours = 360
  case day = 1440

  public var title: String {
    rawValue < 60 ? "\(rawValue) 分钟" : "\(rawValue / 60) 小时"
  }

  func lowerBound(through: Int, start: Int) -> Int {
    max(start, through - rawValue * 60_000)
  }
}

public struct DemoEquityQuery: Encodable, Equatable, Sendable {
  private let op = "demoEquity"
  let sessionId: String
  let startedAt: Int
  let through: Int
  let minutes: Int
  let equity: String

  // 只传本机查询条件。末点金额留在客户端比对。
  private enum CodingKeys: String, CodingKey { case op, sessionId, startedAt, through, minutes }

  func load(_ exchange: @escaping @Sendable (Data) throws -> Data) async throws -> DemoEquityHistory
  {
    struct Reply: Decodable {
      let ok: Bool
      let history: DemoEquityHistory?
    }
    return try await Task.detached(priority: .utility) {
      var data = try JSONEncoder().encode(self)
      data.append(10)
      let reply = try JSONDecoder().decode(Reply.self, from: exchange(data))
      guard reply.ok, let history = reply.history else { throw ClientError.unavailable }
      try history.check(self)
      return history
    }.value
  }
}

public struct DemoEquityHistory: Decodable, Sendable {
  fileprivate struct Sample: Decodable, Sendable {
    let at, segment: Int
    let equity: String
  }
  fileprivate let sessionId: String
  fileprivate let source: DemoSessionStatus.Source
  fileprivate let startedAt, through, minutes, sampleCount: Int
  fileprivate let points: [Sample]

  fileprivate func check(_ request: DemoEquityQuery) throws {
    guard source == .official, sessionId == request.sessionId, startedAt == request.startedAt,
      through == request.through, minutes == request.minutes,
      let period = DemoEquityPeriod(rawValue: minutes),
      (1...576).contains(points.count), sampleCount >= points.count,
      sampleCount <= through - startedAt + 1, points.first?.segment == 0,
      points.last?.at == through, points.last?.equity == request.equity
    else { throw ClientError.mismatch }
    let start = period.lowerBound(through: through, start: startedAt)
    var prior: Sample?
    for point in points {
      guard (start...through).contains(point.at), (0..<sampleCount).contains(point.segment),
        point.equity.range(of: #"\A-?[0-9]{1,70}(?:\.[0-9]{1,32})?\z"#, options: .regularExpression)
          != nil,
        Double(point.equity)?.isFinite == true
      else { throw ClientError.mismatch }
      if let prior {
        guard point.at > prior.at, point.segment >= prior.segment,
          (point.segment - prior.segment) * 20_000 <= point.at - prior.at,
          sampleCount != points.count || point.at - prior.at < 20_000
            || point.segment > prior.segment
        else { throw ClientError.mismatch }
      }
      prior = point
    }
  }
}

/// 只向本场最新一条已核实回执回看。短时段直接读快照，长时段拼接到已核对的同一时点。
public struct DemoEquityWindow: Sendable {
  public typealias Point = DemoSessionStatus.TrendPoint
  public private(set) var points: [Point] = []
  public private(set) var query: DemoEquityQuery?
  public private(set) var sampled = false

  public init(
    status: DemoSessionStatus, period: DemoEquityPeriod, history: DemoEquityHistory? = nil
  ) {
    let live = status.trend
    guard let oldest = live.first, let last = live.last, last.id < 253_402_300_800_000 else {
      return
    }
    let lower = period.lowerBound(through: last.id, start: status.startedAt ?? 1)
    points = live.filter { $0.id >= lower }
    guard oldest.id > lower,
      live.count == 240 || (status.change?.since ?? oldest.id) < oldest.id,
      let start = status.startedAt, start > 0, start <= last.id,
      let sid = status.sessionId,
      sid.range(of: #"\A[a-zA-Z0-9_-]{1,64}\z"#, options: .regularExpression) != nil
    else { return }
    guard let history, history.source == .official, history.sessionId == sid,
      history.startedAt == start,
      history.minutes == period.rawValue, let end = history.points.last,
      let overlap = live.first(where: { $0.id == end.at && $0.equity == end.equity })
    else {
      query = DemoEquityQuery(
        sessionId: sid, startedAt: start, through: last.id, minutes: period.rawValue,
        equity: last.equity)
      return
    }
    // 历史段保留采样前的断线标记。续接真实快照的相对段号，不按压缩后的点距重新断线。
    sampled = history.sampleCount > history.points.count
    points = history.points.compactMap { item in
      guard item.at >= lower, let value = Double(item.equity) else { return nil }
      return Point(
        id: item.at, date: Date(timeIntervalSince1970: Double(item.at) / 1000),
        value: value, equity: item.equity, segment: item.segment)
    }
    for point in live where point.id > overlap.id && point.id >= lower {
      points.append(
        Point(
          id: point.id, date: point.date, value: point.value, equity: point.equity,
          segment: end.segment + (point.segment - overlap.segment)))
    }
  }

  public func nearest(_ time: Date?) -> Point? {
    guard let time, let first = points.first, let last = points.last,
      time >= first.date, time <= last.date
    else { return nil }
    return points.min {
      abs($0.date.timeIntervalSince(time)) < abs($1.date.timeIntervalSince(time))
    }
  }

  public var change: Decimal? {
    guard points.count >= 2, let first = points.first, let last = points.last,
      let initial = Decimal(string: first.equity, locale: Locale(identifier: "en_US_POSIX")),
      let current = Decimal(string: last.equity, locale: Locale(identifier: "en_US_POSIX"))
    else { return nil }
    return current - initial
  }
}
