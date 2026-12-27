import Foundation

#if os(macOS)
  import CryptoKit
  import Darwin
#else
  import Glibc
#endif

/// 主动保存到本地。控制服务只返回白名单 JSONL，永远收不到目标文件路径。
public enum DemoResearch {
  public struct Cursor: Encodable, Hashable, Sendable {
    let through, before, at: Int?
    public init() {
      through = nil
      before = nil
      at = nil
    }
    fileprivate init(_ page: Page) {
      through = page.through
      before = page.before
      at = page.at
    }
  }

  public struct Page: Decodable, Sendable {
    let schema, sessionId, sha256: String
    let lines: [String]
    let through, at: Int
    let before: Int?
  }

  private struct Block: Encodable {
    let count: Int
    let sha256: String
  }

  private struct Manifest: Encodable {
    let schema = "autosali.provmo.v1"
    let kind = "manifest"
    let timeUnit = "UTC_ms"
    let currency = "USDT"
    let unknown = "null"
    let labelRule = "close[t+23h] > open[t]"
    let excluded = ["账户标识", "凭据", "私有请求", "原始异常", "恢复记录"]
    let sessionId, source: String
    let at: Int
    var counts: [String: Int] = [:]
    var blocks: [Block] = []
    var sha256: String?
  }

  public struct Summary: Sendable {
    public let count, labels, fills: Int
  }

  private static func block(
    _ page: Page, session: DemoObservation.Session, manifest: inout Manifest
  )
    throws -> Data
  {
    guard page.schema == manifest.schema, page.sessionId == manifest.sessionId,
      page.at == manifest.at, page.at > 0, !page.lines.isEmpty, page.lines.count <= 240,
      [page.sessionId, page.sha256].allSatisfy({
        $0.range(of: #"\A[0-9a-f]{64}\z"#, options: .regularExpression) != nil
      })
    else { throw ClientError.mismatch }
    var data = Data()
    for line in page.lines {
      let bytes = Data(line.utf8)
      guard !line.contains("\n"), !line.contains("\r"),
        let event = try JSONSerialization.jsonObject(with: bytes) as? [String: Any],
        event["schema"] as? String == page.schema, event["sessionId"] as? String == page.sessionId,
        let kind = event["kind"] as? String, let source = event["source"] as? String,
        [
          "session", "decision", "order", "fill", "account", "risk", "error", "protection",
          "market_label",
        ].contains(kind)
      else { throw ClientError.mismatch }
      if session.source == .fixture {
        guard source == "fixture" else { throw ClientError.mismatch }
      } else if kind == "market_label" {
        guard source == "okx_public_history_candles_1H" else { throw ClientError.mismatch }
      } else {
        guard source == "local" || source == session.source.rawValue else {
          throw ClientError.mismatch
        }
      }
      manifest.counts[kind, default: 0] += 1
      data.append(bytes)
      data.append(10)
    }
    #if os(macOS)
      let digest = SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
      guard digest == page.sha256 else { throw ClientError.mismatch }
    #endif
    manifest.blocks.append(Block(count: page.lines.count, sha256: page.sha256))
    return data
  }

  public static func save(
    session: DemoObservation.Session, to file: URL,
    load: @Sendable (DemoObserveQuery) async throws -> DemoObservation
  ) async throws -> Summary {
    let folder = file.deletingLastPathComponent()
    guard file.isFileURL, file.pathExtension.lowercased() == "jsonl" else {
      throw ClientError.mismatch
    }
    #if os(macOS)
      let attributes = try folder.resourceValues(forKeys: [.volumeIsLocalKey, .isUbiquitousItemKey])
      guard attributes.volumeIsLocal == true, attributes.isUbiquitousItem != true else {
        throw ClientError.mismatch
      }
    #endif
    let temp = folder.appendingPathComponent(".autosali-" + UUID().uuidString)
    let fd = open(temp.path, O_CREAT | O_EXCL | O_WRONLY | O_NOFOLLOW, 0o600)
    guard fd >= 0 else { throw ClientError.unavailable }
    let handle = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
    defer { _ = unlink(temp.path) }

    var cursor = Cursor()
    var result = Manifest(sessionId: "", source: session.source.rawValue, at: 0)
    #if os(macOS)
      var sha = SHA256()
    #endif
    while true {
      try Task.checkCancellation()
      let query = DemoObserveQuery(sessionId: session.id, export: cursor)
      let data = try await load(query)
      guard data.sessionId == session.id, data.session?.source == session.source,
        let page = data.export, page.at <= data.at, page.through > 0,
        cursor.through == nil || page.through == cursor.through,
        page.before.map({ $0 > 0 && $0 <= page.through && $0 < (cursor.before ?? Int.max) }) ?? true
      else { throw ClientError.mismatch }
      if cursor.through == nil {
        result = Manifest(sessionId: page.sessionId, source: session.source.rawValue, at: page.at)
      }
      let bytes = try block(page, session: session, manifest: &result)
      #if os(macOS)
        sha.update(data: bytes)
      #endif
      try handle.write(contentsOf: bytes)
      if page.before == nil { break }
      cursor = Cursor(page)
    }
    #if os(macOS)
      result.sha256 = sha.finalize().map { String(format: "%02x", $0) }.joined()
    #endif
    let encoder = JSONEncoder()
    encoder.outputFormatting = [.sortedKeys, .withoutEscapingSlashes]
    try handle.write(contentsOf: encoder.encode(result) + Data([10]))
    try handle.synchronize()
    try handle.close()
    try Task.checkCancellation()
    // 文件名冲突或通信中断均保留已有文件，不留下不完整的正式导出。
    guard link(temp.path, file.path) == 0 else { throw ClientError.unavailable }
    return Summary(
      count: result.counts.values.reduce(0, +),
      labels: result.counts["market_label"] ?? 0, fills: result.counts["fill"] ?? 0)
  }
}
