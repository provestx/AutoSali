import Foundation

#if os(Linux)
  import Glibc
#else
  import Darwin
#endif

public enum ClientError: LocalizedError {
  case unavailable, mismatch, oversized, timeout
  case rejected(String)

  public var errorDescription: String? {
    switch self {
    case .unavailable: return "后台未连接，请检查本机管理服务。"
    case .mismatch: return "环境、数据格式或参数不符，已阻止操作。"
    case .oversized: return "响应超过本机安全限制。"
    case .timeout: return "等待本机后台响应超时。"
    case .rejected(let reason): return reason
    }
  }
}

public struct Client: Sendable {
  public let directory: URL

  private let unambiguous: Bool

  /// 只在管理界面出现后回报本次启动。参数不能指定任意文件或路径。
  public func windowReady(arguments: [String] = CommandLine.arguments) {
    let prefix = "--autosali-window="
    guard unambiguous, let arg = arguments.first(where: { $0.hasPrefix(prefix) }),
      let token = UUID(uuidString: String(arg.dropFirst(prefix.count)))
    else { return }
    let file = directory.appendingPathComponent("run", isDirectory: true)
      .appendingPathComponent("window-" + token.uuidString.lowercased())
    try? Data("ready".utf8).write(to: file, options: .withoutOverwriting)
  }

  public static func location(
    home: URL = FileManager.default.homeDirectoryForCurrentUser,
    environment: [String: String] = ProcessInfo.processInfo.environment
  ) -> URL? {
    let roots = Set(["AUTOSALI_HOME", "AUTOOKX_HOME"].compactMap { environment[$0] })
    if let path = roots.first {
      guard roots.count == 1, path.hasPrefix("/") else { return nil }
      return URL(fileURLWithPath: path, isDirectory: true)
    }
    let current = home.appendingPathComponent(".autosali", isDirectory: true)
    let old = home.appendingPathComponent(".autookx", isDirectory: true)
    func exists(_ url: URL) -> Bool {
      (try? FileManager.default.attributesOfItem(atPath: url.path)) != nil
    }
    if exists(old) { return exists(current) ? nil : old }
    return current
  }

  public init(directory: URL? = nil) {
    let selected = directory ?? Self.location()
    self.directory = selected ?? URL(fileURLWithPath: "/")
    unambiguous = selected != nil
  }

  public func request(_ request: Request) async throws -> Reply {
    guard unambiguous else { throw ClientError.mismatch }
    return try await Task.detached(priority: .userInitiated) {
      let data = try self.exchange(request.encode())
      let reply = try JSONDecoder().decode(Reply.self, from: data)
      guard reply.ok else { throw ClientError.rejected(reply.message ?? "操作已拒绝") }
      if let snapshot = reply.data { _ = try snapshot.checked() }
      return reply
    }.value
  }

  /// 窗口重连只读取快照，绝不重放核验、启停或其他命令。
  public func liveSnapshot() async throws -> Snapshot {
    guard unambiguous else { throw SnapshotIssue.identity }
    return try await Task.detached(priority: .userInitiated) {
      try Self.readSnapshot { try self.exchange($0) }
    }.value
  }

  static func readSnapshot(exchange: (Data) throws -> Data) throws -> Snapshot {
    let data: Data
    do {
      data = try exchange(Request.snapshot.encode())
    } catch ClientError.mismatch { throw SnapshotIssue.identity }
      catch ClientError.oversized { throw SnapshotIssue.oversized }
      catch ClientError.timeout { throw SnapshotIssue.timeout }
      catch { throw SnapshotIssue.unavailable }
    let reply: Reply
    do {
      reply = try JSONDecoder().decode(Reply.self, from: data)
    } catch let error as DecodingError { throw SnapshotIssue.decoding(error) }
      catch { throw SnapshotIssue.format }
    guard reply.ok else {
      if reply.message == SnapshotIssue.window.rawValue { throw SnapshotIssue.window }
      throw SnapshotIssue.rejected
    }
    guard let snapshot = reply.data else { throw SnapshotIssue.format }
    do {
      return try snapshot.checked()
    } catch {
      // 只在失败分支定位拒绝来源。任何一项不符都不得接纳局部回包。
      if let demo = snapshot.demo, (try? demo.checked()) == nil { throw SnapshotIssue.session }
      do { try snapshot.validateObservations() } catch { throw SnapshotIssue.market }
      throw SnapshotIssue.validation
    }
  }

  /// 只接受本机服务的受理结果。验证、启停结果随后从独立的 snapshot.demo 核对。
  public func demoSession(_ request: DemoSessionRequest, revision: String?) async throws {
    guard unambiguous else { throw ClientError.mismatch }
    try await request.send(revision: revision) { try self.exchange($0) }
  }

  public func demoObserve(_ query: DemoObserveQuery) async throws -> DemoObservation {
    guard unambiguous else { throw ClientError.mismatch }
    return try await query.load { try self.exchange($0) }
  }

  public func demoEquity(_ query: DemoEquityQuery) async throws -> DemoEquityHistory {
    guard unambiguous else { throw ClientError.mismatch }
    return try await query.load { try self.exchange($0) }
  }

  public func modeParts(_ mode: String, confirmed: ModeParts? = nil,
    pins: [String] = [], seats: Int = 5, rollback: Bool = false) async throws -> ModeParts
  {
    guard unambiguous, ["3min","15min","1d"].contains(mode),
      confirmed == nil ? (!rollback && pins.isEmpty) :
        (confirmed?.mode == mode && (rollback ? pins.isEmpty : pins.count == 3))
    else { throw ClientError.mismatch }
    let write = confirmed != nil
    let request = ModeParts.Request(mode: mode, action: write ? (rollback ? "rollback" : "apply") : "list",
      generation: confirmed?.generation, seats: write ? seats : nil,
      pins: write ? pins : nil, confirmed: write ? true : nil)
    return try await ModeParts.load(request) { try self.exchange($0, receiveSeconds: 125) }
  }

  public func demoModules(_ item: FlowCheck, confirmed: DemoModules? = nil,
    key: String? = nil, rollback: Bool = false, restore: Bool = false) async throws -> DemoModules
  {
    guard unambiguous, item.operators, !restore || key == nil, (confirmed == nil) == (key == nil),
      !rollback || (confirmed?.canRollback == true && key == confirmed?.prior)
    else { throw ClientError.mismatch }
    let request = DemoModules.Request(version: item.version, manifest: item.manifest,
      action: restore ? "restore" : confirmed == nil ? "list" : rollback ? "rollback" : "install",
      generation: confirmed?.generation, key: key, confirmed: confirmed == nil ? nil : true)
    return try await DemoModules.load(request) { try self.exchange($0, receiveSeconds: 125) }
  }

  public func checkFlow(lookup: FlowCheck.Lookup? = nil) async throws -> FlowCheck {
    try await pairedFlow(installing: nil, lookup: lookup)
  }

  public func installFlowOperators(confirmed item: FlowCheck) async throws -> FlowCheck {
    try await pairedFlow(installing: item)
  }

  private func pairedFlow(installing item: FlowCheck?, lookup: FlowCheck.Lookup? = nil) async throws -> FlowCheck {
    guard unambiguous else { throw ClientError.mismatch }
    return try await FlowCheck.load(installing: item, lookup: lookup) { try self.exchange($0, receiveSeconds: 125) }
  }

  private func exchange(_ request: Data, receiveSeconds: Int = 5) throws -> Data {
    let request = try WindowIdentity.authorize(request, directory: directory)
    let file = directory.appendingPathComponent("control.sock")
    for (url, kind) in [(directory, FileAttributeType.typeDirectory), (file, .typeSocket)] {
      let info = try FileManager.default.attributesOfItem(atPath: url.path)
      guard (info[.type] as? FileAttributeType) == kind,
        let owner = info[.ownerAccountID] as? NSNumber, owner.uint32Value == getuid(),
        let mode = info[.posixPermissions] as? NSNumber, mode.intValue & 0o077 == 0
      else { throw ClientError.mismatch }
    }
    #if os(Linux)
      let fd = socket(AF_UNIX, Int32(SOCK_STREAM.rawValue), 0)
      let flags = Int32(MSG_NOSIGNAL)
    #else
      let fd = socket(AF_UNIX, SOCK_STREAM, 0)
      let flags: Int32 = 0
    #endif
    guard fd >= 0 else { throw ClientError.unavailable }
    defer { _ = close(fd) }
    #if os(macOS)
      var avoidPipe: Int32 = 1
      guard
        setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &avoidPipe, socklen_t(MemoryLayout<Int32>.size))
          == 0
      else {
        throw ClientError.unavailable
      }
    #endif
    var timeout = timeval(tv_sec: 5, tv_usec: 0)
    for option in [SO_RCVTIMEO, SO_SNDTIMEO] {
      guard setsockopt(fd, SOL_SOCKET, option, &timeout, socklen_t(MemoryLayout<timeval>.size)) == 0
      else {
        throw ClientError.unavailable
      }
    }
    var address = sockaddr_un()
    address.sun_family = sa_family_t(AF_UNIX)
    let path = file.path.utf8CString
    guard path.count <= MemoryLayout.size(ofValue: address.sun_path) else {
      throw ClientError.mismatch
    }
    #if os(macOS)
      address.sun_len = UInt8(MemoryLayout<sockaddr_un>.size)
    #endif
    withUnsafeMutableBytes(of: &address.sun_path) {
      $0.copyBytes(from: path.map { UInt8(bitPattern: $0) })
    }
    let status = withUnsafePointer(to: &address) { ptr in
      ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) {
        connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
      }
    }
    guard status == 0 else { throw ClientError.unavailable }
    try request.withUnsafeBytes { buffer in
      guard let start = buffer.baseAddress else { throw ClientError.mismatch }
      var sent = 0
      while sent < buffer.count {
        let n = send(fd, start.advanced(by: sent), buffer.count - sent, flags)
        if n < 0 && errno == EINTR { continue }
        guard n > 0 else { throw ClientError.unavailable }
        sent += n
      }
    }
    var data = Data()
    var buffer = [UInt8](repeating: 0, count: 16384)
    // SO_RCVTIMEO 仅约束单次 recv，分块回包不得一直占用窗口的同步任务。
    let deadline = ContinuousClock.now.advanced(by: .seconds(receiveSeconds))
    while true {
      guard ContinuousClock.now < deadline else { throw ClientError.timeout }
      let n = buffer.withUnsafeMutableBytes { recv(fd, $0.baseAddress, $0.count, 0) }
      if n < 0 && errno == EINTR { continue }
      if n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == ETIMEDOUT) {
        // 只为配对操作延长首字节等待，绝不重发请求。普通命令仍为 5 秒。
        if receiveSeconds > 5 && data.isEmpty && ContinuousClock.now < deadline { continue }
        throw ClientError.timeout
      }
      guard n > 0 else { throw ClientError.unavailable }
      data.append(contentsOf: buffer.prefix(n))
      guard data.count <= 4 * 1024 * 1024 else { throw ClientError.oversized }
      if data.last == 10 { return data }
    }
  }
}

public struct ObserverStatus: Decodable, Sendable {
  public let run: String
  public let enabled: Bool
  public let samples: Int
  public let missing: Int
  public let dropped: Int
  public let errors: Int
  public let pending: Int
  public let mode: String
  public let clock: Bool

  static func read(_ data: Data) throws -> Self {
    struct Reply: Decodable {
      let ok: Bool
      let observer: ObserverStatus?
    }
    let reply = try JSONDecoder().decode(Reply.self, from: data)
    guard reply.ok, let value = reply.observer, value.mode == "capture",
      UUID(uuidString: value.run) != nil,
      [value.samples, value.missing, value.dropped, value.errors, value.pending].allSatisfy({ $0 >= 0 })
    else { throw ClientError.mismatch }
    return value
  }
}

extension Client {
  public func observer(toggling prior: ObserverStatus? = nil) async throws -> ObserverStatus {
    struct Query: Encodable {
      let op = "demoObserver"
      let run: String?
      let enabled: Bool?
    }
    guard unambiguous else { throw ClientError.mismatch }
    return try await Task.detached(priority: .utility) {
      var data = try JSONEncoder().encode(Query(run: prior?.run, enabled: prior.map { !$0.enabled }))
      data.append(10)
      return try ObserverStatus.read(self.exchange(data))
    }.value
  }
}
