import Foundation
#if os(macOS)
  import Darwin
#else
  import Glibc
#endif

/// 管理窗口实际观察到的运维事件。无自由文本入口，不读取启动日志或交易账本。
public final class OperationsAudit: @unchecked Sendable {
  public enum Module: String, Codable, Sendable {
    case application, backend, market, session, software, model, strategy, diagnostic, account, database
  }
  public enum Action: String, Codable, Sendable {
    case launch, connection, heartbeat, phase, verification, incident, check, status, install
    case revert, locate, backup, stop, installUnified, withdrawUnified, verifyAccess, select, rollback
    case checkSimulation, installSimulation, rollbackSimulation
    case checkReplay, importReplay, runReplay, revertReplay
    case checkDeployment, installDeployment, revertDeployment, rollbackDeployment
    case checkModels, storeDeployment, selectDeployment, followDeployment, pinDeployment
    case checkComponents, installComponent, selectComponent, rollbackComponent, withdrawComponent
    case verify, configure, delete, start, monitor, pause, end, unknown
  }
  public enum Result: String, Codable, Sendable {
    case started, available, unavailable, recovered, observed, accepted, failed, succeeded
    case blocked, retrying, unknown
  }
  public struct Summary: Sendable {
    public let count, skipped, dates, failedWrites: Int
  }
  private struct Incident: Codable, Sendable {
    let stage, kind, endpoint: String
    let check, code: String?
    let http, recovered, retryAt, rttMs, offsetMs, sampleAgeMs: Int?
    let first, last, count: Int
    let pending: Bool

    init?(_ d: RunDiagnostic) {
      guard d.valid else { return nil }
      stage = d.faultStage
      kind = d.faultKind
      endpoint = d.faultEndpoint
      check = d.faultCheck
      code = d.faultCode
      http = d.faultHTTP
      rttMs = d.faultRttMs
      offsetMs = d.faultOffsetMs
      sampleAgeMs = d.faultSampleAgeMs
      recovered = d.faultRecovered
      retryAt = d.faultRetryAt
      first = d.faultFirst
      last = d.faultLast
      count = d.faultCount
      pending = d.faultPending
    }
    var valid: Bool {
      RunDiagnostic.auditFields(stage, kind, endpoint, check)
        && (http.map { (100...599).contains($0) } ?? true)
        && (code.map { $0.range(of: #"\A[0-9]{1,5}(?:_[0-9]{1,4})?\z"#, options: .regularExpression) != nil } ?? true)
        && count > 0 && first > 0 && last >= first
        && [first, last, recovered, retryAt].compactMap { $0 }.allSatisfy { $0 > 0 && $0 < 253402300800000 }
    }
  }
  private struct Entry: Codable, Sendable {
    let at: Int
    let module: Module
    let action: Action
    let result: Result
    let version, phase: String?
    let diagnostic: Incident?
    var beijing: String?
    var valid: Bool {
      at > 0 && at < 253402300800000 && (diagnostic?.valid ?? true)
        && (phase.map { DemoSessionStatus.Phase(rawValue: $0) != nil } ?? true)
        && (version == nil || OperationsAudit.version(version) != nil)
    }
  }
  private struct Manifest: Encodable {
    let kind = "manifest"
    let schema = "autosali.operations.v1"
    let timeZone = "Asia/Shanghai"
    let timeUnit = "UTC_ms"
    let retentionDays = 30
    let scope = "management_window_observations"
    let complete = false
    let limitsPerDayBytes = 8_388_608
    let limitations = ["before_install", "window_closed", "between_polls", "rotation_or_write_failure", "daily_size_limit"]
    let fromUtcMs, cutoffUtcMs, count, skipped, failedWritesThisLaunch: Int
    let firstObservedAt, lastObservedAt: Int?
    let datesWithRecords: [String]
  }

  private let root: URL?
  // 所有可变状态与文件操作都限于此串行队列，不占用后台会话或主线程。
  private let queue = DispatchQueue(label: "local.autosali.operations", qos: .utility)
  private var lastRotation = ""
  private var failedWrites = 0
  private var lastWritten: Int?
  public func writeStatus() async -> (last: Int?, failures: Int) {
    await withCheckedContinuation { reply in
      queue.async { reply.resume(returning: (self.lastWritten, self.failedWrites)) }
    }
  }
  public init(root: URL?) { self.root = root }

  private static func version(_ raw: String?) -> String? {
    guard let raw, raw.range(of: #"\A[0-9]{1,3}\.[0-9]{1,3}(?:\.[0-9]{1,3})?(?:-unified-r[0-9]{1,2})?\z"#,
      options: .regularExpression) != nil else { return nil }
    return raw
  }
  private static func day(_ ms: Int) -> String { String(ShanghaiClock.event(ms).prefix(10)) }
  private static func window(_ date: Date) throws -> Int {
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = ShanghaiClock.zone
    guard let oldest = calendar.date(byAdding: .day, value: -29, to: date)
    else { throw ClientError.mismatch }
    return try DemoResearch.dayBounds(oldest).start
  }

  public func record(
    _ module: Module, _ action: Action, _ result: Result, version: String? = nil,
    phase: DemoSessionStatus.Phase? = nil, diagnostic: RunDiagnostic? = nil, now: Date = Date()
  ) {
    let entry = Entry(at: Int(now.timeIntervalSince1970 * 1000), module: module, action: action,
      result: result, version: Self.version(version), phase: phase?.rawValue,
      diagnostic: diagnostic.flatMap(Incident.init))
    queue.async {
      do {
        guard entry.valid else { throw ClientError.mismatch }
        let folder = try self.directory()
        try self.rotate(folder, now: now)
        let url = folder.appendingPathComponent(Self.day(entry.at) + ".jsonl")
        let raw = try JSONEncoder().encode(entry) + Data([10])
        let handle = try self.openLog(url, appending: raw.count)
        defer { try? handle.close() }
        try handle.write(contentsOf: raw)
        self.lastWritten = entry.at
      } catch { self.failedWrites += 1 }
    }
  }

  private func directory() throws -> URL {
    guard let root, root.isFileURL else { throw ClientError.unavailable }
    let folder = root.appendingPathComponent("operations", isDirectory: true)
    for url in [root, folder] {
      if url == folder && mkdir(url.path, 0o700) != 0 && errno != EEXIST { throw ClientError.unavailable }
      let a = try FileManager.default.attributesOfItem(atPath: url.path)
      guard a[.type] as? FileAttributeType == .typeDirectory,
        (a[.ownerAccountID] as? NSNumber)?.uint32Value == getuid(),
        let mode = a[.posixPermissions] as? NSNumber, mode.intValue & 0o077 == 0
      else { throw ClientError.unavailable }
    }
    return folder
  }

  private func openLog(_ url: URL, appending: Int = 0) throws -> FileHandle {
    let flags = (appending > 0 ? O_CREAT | O_APPEND | O_WRONLY : O_RDONLY) | O_NOFOLLOW | O_NONBLOCK
    let fd = open(url.path, flags, mode_t(0o600))
    guard fd >= 0 else { throw ClientError.unavailable }
    var s = stat()
    guard fstat(fd, &s) == 0, s.st_uid == getuid(), s.st_nlink == 1,
      s.st_mode & 0o170000 == 0o100000, s.st_mode & 0o077 == 0,
      s.st_size <= 8_388_608 - Int64(appending)
    else { _ = close(fd); throw ClientError.unavailable }
    return FileHandle(fileDescriptor: fd, closeOnDealloc: true)
  }

  private func rotate(_ folder: URL, now: Date) throws {
    let day = Self.day(Int(now.timeIntervalSince1970 * 1000))
    guard lastRotation != day else { return }
    let oldest = Self.day(try Self.window(now))
    for name in try FileManager.default.contentsOfDirectory(atPath: folder.path)
    where name.range(of: #"\A[0-9]{4}-[0-9]{2}-[0-9]{2}\.jsonl\z"#, options: .regularExpression) != nil
      && name < oldest {
      let url = folder.appendingPathComponent(name)
      let attrs = try FileManager.default.attributesOfItem(atPath: url.path)
      guard attrs[.type] as? FileAttributeType == .typeRegular else { continue }
      if unlink(url.path) != 0 { failedWrites += 1 }
    }
    lastRotation = day
  }

  public func export(day: Date?, to file: URL, now: Date = Date()) async throws -> Summary {
    try await withCheckedThrowingContinuation { continuation in
      queue.async {
        do { continuation.resume(returning: try self.write(day: day, to: file, now: now)) }
        catch { continuation.resume(throwing: error) }
      }
    }
  }

  private func write(day: Date?, to file: URL, now: Date) throws -> Summary {
    let folder = try directory()
    try rotate(folder, now: now)
    let parent = file.deletingLastPathComponent()
    guard file.isFileURL, file.pathExtension.lowercased() == "jsonl",
      file.lastPathComponent.lowercased() != "redacted-simulation.jsonl",
      parent.resolvingSymlinksInPath().path != folder.resolvingSymlinksInPath().path
    else { throw ClientError.mismatch }
    #if os(macOS)
      let attributes = try parent.resourceValues(forKeys: [.volumeIsLocalKey, .isUbiquitousItemKey])
      guard attributes.volumeIsLocal == true, attributes.isUbiquitousItem != true
      else { throw ClientError.mismatch }
    #endif
    let oldest = try Self.window(now)
    let interval = try day.map { try DemoResearch.dayBounds($0) }
    let start = interval?.start ?? oldest
    let cutoff = min((interval?.end ?? Int.max) - 1, Int(now.timeIntervalSince1970 * 1000))
    guard start >= oldest, start <= cutoff else { throw ClientError.mismatch }
    let temp = parent.appendingPathComponent(".autosali-ops-" + UUID().uuidString)
    let fd = open(temp.path, O_CREAT | O_EXCL | O_WRONLY | O_NOFOLLOW, mode_t(0o600))
    guard fd >= 0 else { throw ClientError.unavailable }
    let handle = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
    defer { _ = unlink(temp.path) }
    var count = 0, skipped = 0
    var first: Int?, last: Int?
    var dates = Set<String>()
    let encoder = JSONEncoder()
    encoder.outputFormatting = [.sortedKeys]
    let names = try FileManager.default.contentsOfDirectory(atPath: folder.path).sorted()
    for name in names where name >= Self.day(start) + ".jsonl" && name <= Self.day(cutoff) + ".jsonl" {
      guard name.range(of: #"\A[0-9]{4}-[0-9]{2}-[0-9]{2}\.jsonl\z"#, options: .regularExpression) != nil
      else { continue }
      let input = try openLog(folder.appendingPathComponent(name))
      defer { try? input.close() }
      let contents = try input.readToEnd() ?? Data()
      for line in contents.split(separator: 10) {
        guard line.count < 4096, var e = try? JSONDecoder().decode(Entry.self, from: line),
          e.valid, Self.day(e.at) + ".jsonl" == name else { skipped += 1; continue }
        guard (start...cutoff).contains(e.at) else { continue }
        e.beijing = ShanghaiClock.event(e.at)
        try handle.write(contentsOf: encoder.encode(e) + Data([10]))
        count += 1
        dates.insert(Self.day(e.at))
        first = min(first ?? e.at, e.at)
        last = max(last ?? e.at, e.at)
      }
    }
    let summary = Summary(count: count, skipped: skipped, dates: dates.count, failedWrites: failedWrites)
    if count == 0 { return summary }
    let manifest = Manifest(fromUtcMs: start, cutoffUtcMs: cutoff, count: count, skipped: skipped,
      failedWritesThisLaunch: failedWrites, firstObservedAt: first, lastObservedAt: last,
      datesWithRecords: dates.sorted())
    try handle.write(contentsOf: encoder.encode(manifest) + Data([10]))
    try handle.synchronize()
    try handle.close()
    guard link(temp.path, file.path) == 0 else { throw ClientError.unavailable }
    return summary
  }
}
