import Foundation

#if os(Linux)
  import Glibc
#else
  import Darwin
#endif

public enum ClientError: LocalizedError {
  case unavailable, mismatch, oversized
  case rejected(String)

  public var errorDescription: String? {
    switch self {
    case .unavailable: return "后台未连接，请检查本机管理服务。"
    case .mismatch: return "环境、数据格式或参数不符，已阻止操作。"
    case .oversized: return "响应超过本机安全限制。"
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

  private func exchange(_ request: Data) throws -> Data {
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
    while true {
      let n = buffer.withUnsafeMutableBytes { recv(fd, $0.baseAddress, $0.count, 0) }
      if n < 0 && errno == EINTR { continue }
      guard n > 0 else { throw ClientError.unavailable }
      data.append(contentsOf: buffer.prefix(n))
      guard data.count <= 4 * 1024 * 1024 else { throw ClientError.oversized }
      if data.last == 10 { return data }
    }
  }
}
